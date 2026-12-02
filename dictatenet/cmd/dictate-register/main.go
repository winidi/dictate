// Command dictate-register hands out anonymous accounts on a Dictate
// network (a Headscale run by the operator, "variant 2"). It runs next to
// Headscale and is the only holder of a Headscale API key.
//
// A Dictate PC asks once:
//
//	POST /v1/register                    (no body, no e-mail, no name)
//	→ 201 {"control_url":"https://…","account":"d-…","account_secret":"…",
//	       "pc_key":"hskey-auth-…","pc_key_expires":"…",
//	       "phone_key":"hskey-auth-…","phone_key_expires":"…"}
//
// The service creates one Headscale user per Dictate user (the PC and its
// phones), a single-use key for the PC and a single-use, short-lived key for
// the phone. The ACL policy (autogroup:self) lets a user's devices reach only
// each other. Later the PC can ask for a fresh phone key, or delete
// everything:
//
//	POST /v1/phone-key {"account":"d-…","account_secret":"…"} → {"phone_key":…,"expires":…}
//	POST /v1/forget    {"account":"d-…","account_secret":"…"} → 204 (nodes and user deleted)
//
// account_secret = HMAC(server secret, account): nothing per account is
// stored here, the secret file is the only state. No request is logged with
// its address; addresses live only in the in-memory rate limiter.
package main

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

const accountPrefix = "d-"

type config struct {
	listen        string
	headscale     string
	apiKeyFile    string
	controlURL    string
	secretFile    string
	pcTTL         time.Duration
	phoneTTL      time.Duration
	perHour       float64
	burst         float64
	globalPerHour float64
	globalBurst   float64
	maxUsers      int
	trustedProxy  string
	sweepEvery    time.Duration
	orphanAfter   time.Duration
}

type service struct {
	cfg     config
	hs      *headscaleAPI
	secret  []byte
	reg     *limiter // registrations
	keys    *limiter // phone-key and forget requests
	proxies []netip.Prefix
	logf    func(format string, a ...any)

	mu        sync.Mutex
	userCount int // cached, refreshed by the sweep; guards maxUsers
}

func main() {
	var c config
	flag.StringVar(&c.listen, "listen", ":8090", "listen address")
	flag.StringVar(&c.headscale, "headscale", "http://headscale:8080", "Headscale's internal address (API)")
	flag.StringVar(&c.apiKeyFile, "api-key-file", "/run/secrets/headscale_api_key", "file with the Headscale API key")
	flag.StringVar(&c.controlURL, "control-url", "", "public control URL handed to clients (required)")
	flag.StringVar(&c.secretFile, "secret-file", "/data/register.secret", "HMAC secret for account secrets (created if missing)")
	flag.DurationVar(&c.pcTTL, "pc-key-ttl", time.Hour, "lifetime of the PC's single-use key")
	flag.DurationVar(&c.phoneTTL, "phone-key-ttl", 30*time.Minute, "lifetime of the phone's single-use key")
	flag.Float64Var(&c.perHour, "rate-per-hour", 4, "registrations per hour per IPv4 address or IPv6 /64")
	flag.Float64Var(&c.burst, "rate-burst", 3, "burst of registrations per address")
	flag.Float64Var(&c.globalPerHour, "global-per-hour", 600, "registrations per hour in total")
	flag.Float64Var(&c.globalBurst, "global-burst", 60, "burst of registrations in total")
	flag.IntVar(&c.maxUsers, "max-users", 20000, "refuse new accounts beyond this many (0 = no limit)")
	flag.StringVar(&c.trustedProxy, "trusted-proxy", "", "comma-separated CIDRs of reverse proxies whose X-Forwarded-For is believed")
	flag.DurationVar(&c.sweepEvery, "sweep-every", time.Hour, "how often accounts that never got a device are removed")
	flag.DurationVar(&c.orphanAfter, "orphan-after", 24*time.Hour, "an account without any device is removed after this long")
	flag.Parse()
	if c.controlURL == "" {
		log.Fatal("-control-url is required")
	}
	apiKey, err := os.ReadFile(c.apiKeyFile)
	if err != nil {
		log.Fatalf("api key: %v", err)
	}
	secret, err := loadSecret(c.secretFile)
	if err != nil {
		log.Fatalf("secret: %v", err)
	}
	s, err := newService(c, &headscaleAPI{base: c.headscale, apiKey: strings.TrimSpace(string(apiKey)),
		hc: &http.Client{Timeout: 20 * time.Second}}, secret, log.Printf)
	if err != nil {
		log.Fatal(err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go s.sweepLoop(ctx)
	srv := &http.Server{Addr: c.listen, Handler: s.routes(), ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout: 20 * time.Second, WriteTimeout: 30 * time.Second, MaxHeaderBytes: 16 << 10}
	go func() {
		<-ctx.Done()
		sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		srv.Shutdown(sctx)
	}()
	log.Printf("dictate-register on %s, control %s, headscale %s", c.listen, c.controlURL, c.headscale)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}

func newService(c config, hs *headscaleAPI, secret []byte, logf func(string, ...any)) (*service, error) {
	if len(secret) < 32 {
		return nil, errors.New("secret too short")
	}
	s := &service{cfg: c, hs: hs, secret: secret, logf: logf,
		reg: newLimiter(c.perHour, c.burst, c.globalPerHour, c.globalBurst),
		// phone keys: a PC needs one per phone it pairs; 20/h per address
		keys: newLimiter(20, 10, 2000, 200),
	}
	for _, p := range strings.Split(c.trustedProxy, ",") {
		if p = strings.TrimSpace(p); p == "" {
			continue
		}
		pf, err := netip.ParsePrefix(p)
		if err != nil {
			return nil, fmt.Errorf("trusted-proxy: %w", err)
		}
		s.proxies = append(s.proxies, pf)
	}
	s.userCount = -1
	return s, nil
}

func loadSecret(path string) ([]byte, error) {
	b, err := os.ReadFile(path)
	if err == nil {
		return hex.DecodeString(strings.TrimSpace(string(b)))
	}
	if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	b = make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		return nil, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return nil, err
	}
	if err := os.WriteFile(path, []byte(hex.EncodeToString(b)+"\n"), 0o600); err != nil {
		return nil, err
	}
	return b, nil
}

func (s *service) accountSecret(account string) string {
	m := hmac.New(sha256.New, s.secret)
	io.WriteString(m, "dictate-account:"+account)
	return base64.RawURLEncoding.EncodeToString(m.Sum(nil))
}

func (s *service) checkAccount(account, secret string) bool {
	if !strings.HasPrefix(account, accountPrefix) || len(account) > 64 {
		return false
	}
	return hmac.Equal([]byte(s.accountSecret(account)), []byte(secret))
}

func (s *service) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/register", s.handleRegister)
	mux.HandleFunc("POST /v1/phone-key", s.handlePhoneKey)
	mux.HandleFunc("POST /v1/forget", s.handleForget)
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "ok\n") })
	return mux
}

// clientIP: the TCP peer, or the last X-Forwarded-For hop when the peer is
// a trusted reverse proxy. Used for rate limiting only, never stored.
func (s *service) clientIP(r *http.Request) netip.Addr {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	ip, _ := netip.ParseAddr(host)
	ip = ip.Unmap()
	for _, p := range s.proxies {
		if p.Contains(ip) {
			xff := r.Header.Get("X-Forwarded-For")
			parts := strings.Split(xff, ",")
			if fwd, err := netip.ParseAddr(strings.TrimSpace(parts[len(parts)-1])); err == nil {
				return fwd.Unmap()
			}
		}
	}
	return ip
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(code)
	json.NewEncoder(w).Encode(v)
}

func tooMany(w http.ResponseWriter, reason string) {
	w.Header().Set("Retry-After", "900")
	writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": "rate limited", "scope": reason})
}

func newAccountName() string {
	b := make([]byte, 10)
	rand.Read(b)
	return accountPrefix + hex.EncodeToString(b)
}

func (s *service) handleRegister(w http.ResponseWriter, r *http.Request) {
	if ok, why := s.reg.allow(s.clientIP(r)); !ok {
		tooMany(w, why)
		return
	}
	ctx := r.Context()
	if s.cfg.maxUsers > 0 {
		s.mu.Lock()
		n := s.userCount
		s.mu.Unlock()
		if n >= s.cfg.maxUsers {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "this network is full"})
			return
		}
	}
	account := newAccountName()
	user, err := s.hs.CreateUser(ctx, account)
	if err != nil {
		s.logf("register: create user: %v", err)
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": "coordination server unavailable"})
		return
	}
	pcKey, err := s.hs.CreatePreAuthKey(ctx, user.ID, s.cfg.pcTTL)
	if err == nil {
		var phoneKey hsPreAuthKey
		phoneKey, err = s.hs.CreatePreAuthKey(ctx, user.ID, s.cfg.phoneTTL)
		if err == nil {
			s.mu.Lock()
			if s.userCount >= 0 {
				s.userCount++
			}
			s.mu.Unlock()
			writeJSON(w, http.StatusCreated, map[string]any{
				"control_url":       s.cfg.controlURL,
				"account":           account,
				"account_secret":    s.accountSecret(account),
				"pc_key":            pcKey.Key,
				"pc_key_expires":    pcKey.Expiration,
				"phone_key":         phoneKey.Key,
				"phone_key_expires": phoneKey.Expiration,
			})
			return
		}
	}
	s.logf("register: create keys: %v", err)
	s.hs.DeleteUser(context.Background(), user.ID) // do not leave a half-made account
	writeJSON(w, http.StatusBadGateway, map[string]string{"error": "coordination server unavailable"})
}

type accountReq struct {
	Account string `json:"account"`
	Secret  string `json:"account_secret"`
}

func (s *service) readAccount(w http.ResponseWriter, r *http.Request) (accountReq, bool) {
	if ok, why := s.keys.allow(s.clientIP(r)); !ok {
		tooMany(w, why)
		return accountReq{}, false
	}
	var a accountReq
	if err := json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&a); err != nil || !s.checkAccount(a.Account, a.Secret) {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "unknown account"})
		return accountReq{}, false
	}
	return a, true
}

func (s *service) handlePhoneKey(w http.ResponseWriter, r *http.Request) {
	a, ok := s.readAccount(w, r)
	if !ok {
		return
	}
	user, found, err := s.hs.FindUser(r.Context(), a.Account)
	if err != nil {
		s.logf("phone-key: %v", err)
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": "coordination server unavailable"})
		return
	}
	if !found {
		writeJSON(w, http.StatusGone, map[string]string{"error": "account was removed"})
		return
	}
	k, err := s.hs.CreatePreAuthKey(r.Context(), user.ID, s.cfg.phoneTTL)
	if err != nil {
		s.logf("phone-key: %v", err)
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": "coordination server unavailable"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"phone_key": k.Key, "expires": k.Expiration})
}

// handleForget deletes the account's devices and the account itself (the
// right to erasure, without having to write to anybody).
func (s *service) handleForget(w http.ResponseWriter, r *http.Request) {
	a, ok := s.readAccount(w, r)
	if !ok {
		return
	}
	if err := s.deleteAccount(r.Context(), a.Account); err != nil {
		s.logf("forget: %v", err)
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": "coordination server unavailable"})
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

func (s *service) deleteAccount(ctx context.Context, account string) error {
	user, found, err := s.hs.FindUser(ctx, account)
	if err != nil || !found {
		return err
	}
	nodes, err := s.hs.ListNodes(ctx, account)
	if err != nil {
		return err
	}
	for _, n := range nodes {
		if n.User.Name == account {
			if err := s.hs.DeleteNode(ctx, n.ID); err != nil {
				return err
			}
		}
	}
	return s.hs.DeleteUser(ctx, user.ID)
}

// sweep removes accounts that never got a device within orphanAfter (a
// registration that was abandoned, or abuse), and refreshes the user count.
func (s *service) sweep(ctx context.Context) (removed int, err error) {
	users, err := s.hs.ListUsers(ctx)
	if err != nil {
		return 0, err
	}
	nodes, err := s.hs.ListNodes(ctx, "")
	if err != nil {
		return 0, err
	}
	has := map[string]bool{}
	for _, n := range nodes {
		has[n.User.Name] = true
	}
	ours := 0
	for _, u := range users {
		if !strings.HasPrefix(u.Name, accountPrefix) {
			continue
		}
		if !has[u.Name] && !u.CreatedAt.IsZero() && time.Since(u.CreatedAt) > s.cfg.orphanAfter {
			if err := s.hs.DeleteUser(ctx, u.ID); err == nil {
				removed++
				continue
			}
		}
		ours++
	}
	s.mu.Lock()
	s.userCount = ours
	s.mu.Unlock()
	return removed, nil
}

func (s *service) sweepLoop(ctx context.Context) {
	t := time.NewTicker(s.cfg.sweepEvery)
	defer t.Stop()
	for {
		if n, err := s.sweep(ctx); err != nil {
			s.logf("sweep: %v", err)
		} else if n > 0 {
			s.logf("sweep: removed %d accounts without devices", n)
		}
		s.reg.gc()
		s.keys.gc()
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}
