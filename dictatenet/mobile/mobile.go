// Package mobile is the gomobile-bindable face of the node for the Android
// app (gomobile bind -target=android ./mobile → dictatenet.aar, Java/Kotlin
// package "mobile").
//
// How the app's HTTP client reaches the tailnet: through RoundTrip, an
// exported request function. The app's OkHttp interceptor hands requests
// for tailnet hosts to RoundTrip, which sends them through the node's
// user-space network stack and returns status, headers and body. There is
// no listening socket at all, so no other app on the phone can use the
// node (tsnet's alternative, Loopback(), opens a SOCKS5 proxy and the
// LocalAPI on 127.0.0.1 guarded only by a password; every app on the phone
// can connect to 127.0.0.1). Dictate's requests are small (a few hundred KB
// of audio, a short text back), so buffering whole bodies costs nothing.
//
// Only one node per process. All functions are safe to call from any thread.
package mobile

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/winidi/dictatenet/node"
	"github.com/winidi/dictatenet/tlspin"
)

// EventHandler receives events as JSON, e.g. {"event":"login_url","url":"…"},
// {"event":"running","name":"…","ips":[…]}, {"event":"state","state":"NeedsLogin"},
// {"event":"error","message":"…"}, {"event":"stopped"}.
type EventHandler interface {
	OnEvent(json string)
}

// Response of RoundTrip. Headers are "Name: value" lines.
type Response struct {
	Status  int
	Headers string
	Body    []byte
}

// UDPPort is the phone node's WireGuard port: fixed, so the PC's cached
// direct path stays valid when the app restarts the node.
const UDPPort = 41643

// MaxResponseBytes bounds a response body (Dictate answers are tiny).
const MaxResponseBytes = 8 << 20

var (
	mu      sync.Mutex
	current *node.Node
	handler EventHandler
	client  *http.Client
	verbose bool
	pins    []string          // pinned PC node keys; applied at Start and on change
	tlsPins map[string]string // host → PC certificate fingerprint; applied at Start and on change
)

// SetPinnedPeers pins the PC(s) this phone may talk to: node keys
// ("nodekey:<hex>"), separated by commas or new lines, from the join code.
// Every request then goes only to a peer with one of these keys; anything
// else fails with "not the paired PC" before a byte is sent. "" switches
// pinning off. May be called before or after Start.
func SetPinnedPeers(keys string) error {
	var list []string
	for _, k := range strings.FieldsFunc(keys, func(r rune) bool { return r == ',' || r == '\n' || r == ' ' }) {
		if _, err := node.ParseNodeKey(k); err != nil {
			return err
		}
		list = append(list, k)
	}
	mu.Lock()
	pins = list
	n := current
	mu.Unlock()
	if n != nil {
		return n.SetPinnedPeers(list)
	}
	return nil
}

// SetTLSPins pins the PC's TLS certificate per server host, from the join
// code's tls parameter: entries "host=sha256:<64 hex>", separated by commas
// or new lines (host as in the server URL: name or address). Requests to
// such a host must then be https and reach exactly that certificate's key
// (end to end, whatever the coordination server does); plain http to it is
// refused, never sent. "" switches TLS pinning off. May be called before or
// after Start.
func SetTLSPins(entries string) error {
	m, err := parseTLSPins(entries)
	if err != nil {
		return err
	}
	mu.Lock()
	tlsPins = m
	n := current
	mu.Unlock()
	if n != nil {
		return n.SetTLSPins(m)
	}
	return nil
}

func parseTLSPins(entries string) (map[string]string, error) {
	raw := map[string]string{}
	for _, e := range strings.FieldsFunc(entries, func(r rune) bool { return r == ',' || r == '\n' || r == ' ' }) {
		host, fp, ok := strings.Cut(e, "=")
		if !ok || strings.TrimSpace(host) == "" {
			return nil, fmt.Errorf("TLS pin %q: want host=sha256:<hex>", e)
		}
		raw[host] = fp
	}
	return node.ParseTLSPins(raw)
}

// tlsPinFor is the pinned fingerprint for host ("" = none).
func tlsPinFor(host string) string {
	mu.Lock()
	defer mu.Unlock()
	return tlsPins[tlspin.NormHost(host)]
}

// IsPinError reports whether an error message from RoundTrip is a pin
// mismatch (the network led somewhere other than the paired PC): a wrong
// node key, or a server without the pinned certificate.
func IsPinError(message string) bool {
	return strings.Contains(message, "is not the paired PC")
}

// NodeKey is this phone's own node key ("" before it has one).
func NodeKey() string {
	mu.Lock()
	n := current
	mu.Unlock()
	if n == nil {
		return ""
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return n.NodeKey(ctx)
}

// SetVerbose sends the backend's (redacted) logs to logcat (tag GoLog).
func SetVerbose(on bool) {
	mu.Lock()
	verbose = on
	mu.Unlock()
}

// Version is "<this package> / tailscale.com <version>".
func Version() string {
	return "dictatenet 0.1.0-prototype / tailscale.com " + node.TailscaleVersion()
}

func emit(h EventHandler, v any) {
	if h == nil {
		return
	}
	b, err := json.Marshal(v)
	if err != nil {
		return
	}
	h.OnEvent(string(b))
}

// Start brings the node up in the background. dir must be app-private
// storage (Context.getFilesDir()/tsnet); controlURL "" means Tailscale;
// authKey may be "" (interactive login: a login_url event follows) and is
// ignored when dir already holds a registered node. Calling Start while a
// node runs is an error; Stop first.
func Start(dir, hostname, controlURL, authKey string, h EventHandler) error {
	mu.Lock()
	defer mu.Unlock()
	if current != nil {
		return errors.New("already started")
	}
	v := verbose
	// An app process has no writable TMPDIR by default (/data/local/tmp).
	tmp := filepath.Join(dir, "tmp")
	if err := os.MkdirAll(tmp, 0o700); err == nil {
		os.Setenv("TMPDIR", tmp)
	}
	n, err := node.New(node.Config{
		Dir: dir, Hostname: hostname, ControlURL: controlURL, AuthKey: authKey, Port: UDPPort,
		// A plain-http control server is only accepted on loopback (a
		// development Headscale through adb reverse); its relay then
		// speaks plain HTTP as well.
		PlainDERP: strings.HasPrefix(controlURL, "http://"),
		Logf: func(line string) {
			if v {
				log.Print(line)
			}
		},
	})
	if err != nil {
		return err
	}
	if err := n.SetPinnedPeers(pins); err != nil {
		return err
	}
	if err := n.SetTLSPins(tlsPins); err != nil {
		return err
	}
	err = n.Start(func(e node.Event) { emit(h, e) })
	if err != nil {
		n.Close()
		return err
	}
	current, handler = n, h
	client = n.HTTPClient(0)
	return nil
}

// Stop shuts the node down (state stays in dir for the next Start).
func Stop() {
	mu.Lock()
	n, h := current, handler
	current, handler, client = nil, nil, nil
	mu.Unlock()
	if n != nil {
		n.Close()
		emit(h, map[string]string{"event": "stopped"})
	}
}

// Logout removes this phone from the tailnet and forgets its keys.
func Logout() error {
	mu.Lock()
	n := current
	mu.Unlock()
	if n == nil {
		return errors.New("not started")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	return n.Logout(ctx)
}

// IsRunning: the node is connected to its tailnet.
func IsRunning() bool {
	mu.Lock()
	n := current
	mu.Unlock()
	return n != nil && n.State() == "Running"
}

// State is the backend state ("" when not started).
func State() string {
	mu.Lock()
	n := current
	mu.Unlock()
	if n == nil {
		return ""
	}
	return n.State()
}

// Status as JSON (state, name, ips, tailnet, magic_dns_suffix, login_url).
func Status() string {
	mu.Lock()
	n := current
	mu.Unlock()
	if n == nil {
		return `{"state":""}`
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	st, err := n.Status(ctx)
	if err != nil {
		b, _ := json.Marshal(map[string]string{"state": n.State(), "error": err.Error()})
		return string(b)
	}
	if st.LoginURL == "" {
		st.LoginURL = n.LoginURL()
	}
	b, _ := json.Marshal(st)
	return string(b)
}

// WaitRunning blocks up to timeoutMillis for the node to be Running and
// its home relay connected (see node.WaitReady).
func WaitRunning(timeoutMillis int) bool {
	deadline := time.Now().Add(time.Duration(timeoutMillis) * time.Millisecond)
	for {
		mu.Lock()
		n := current
		mu.Unlock()
		if n != nil && n.State() == "Running" {
			// Then at most 3 s for the home relay: without one, direct
			// paths may still work, so do not hold the request longer.
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			n.WaitReady(ctx)
			cancel()
			return true
		}
		if time.Now().After(deadline) {
			return false
		}
		time.Sleep(100 * time.Millisecond)
	}
}

// RoundTrip sends one HTTP request through the tailnet. Only tailnet
// addresses are reachable (a name the tailnet does not know fails instead
// of going to the internet). An https URL is encrypted end to end by this
// node (TLS inside the tailnet); for a host with a TLS pin (SetTLSPins) only
// https is allowed. timeoutMillis bounds the whole exchange.
func RoundTrip(method, url, headers string, body []byte, timeoutMillis int) (*Response, error) {
	mu.Lock()
	n, c := current, client
	mu.Unlock()
	if n == nil || c == nil {
		return nil, errors.New("tailnet: not started")
	}
	if timeoutMillis <= 0 {
		timeoutMillis = 60000
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(timeoutMillis)*time.Millisecond)
	defer cancel()
	if !n.HomeDERPReady(ctx) {
		// Just started (or reconnecting): wait for the node and its home
		// relay (at most 5 s of the budget) instead of failing or letting
		// the first connection hang in SYN retransmits.
		wctx, wcancel := context.WithTimeout(ctx, 5*time.Second)
		ok := n.WaitReady(wctx)
		wcancel()
		if !ok {
			return nil, fmt.Errorf("tailnet: not connected (%s)", n.State())
		}
	}
	return roundTrip(ctx, c, method, url, headers, body)
}

// roundTrip is RoundTrip after the node is ready (tests call it with a
// client over plain TCP).
func roundTrip(ctx context.Context, c *http.Client, method, url, headers string, body []byte) (*Response, error) {
	var rd io.Reader
	if len(body) > 0 {
		rd = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, url, rd)
	if err != nil {
		return nil, err
	}
	for _, line := range strings.Split(headers, "\n") {
		k, v, ok := strings.Cut(line, ":")
		if ok && strings.TrimSpace(k) != "" {
			req.Header.Add(strings.TrimSpace(k), strings.TrimSpace(v))
		}
	}
	req.ContentLength = int64(len(body))
	resp, err := c.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, MaxResponseBytes+1))
	if err != nil {
		return nil, err
	}
	if len(data) > MaxResponseBytes {
		return nil, errors.New("tailnet: response too large")
	}
	var hb strings.Builder
	for k, vs := range resp.Header {
		for _, v := range vs {
			hb.WriteString(k)
			hb.WriteString(": ")
			hb.WriteString(v)
			hb.WriteString("\n")
		}
	}
	return &Response{Status: resp.StatusCode, Headers: hb.String(), Body: data}, nil
}
