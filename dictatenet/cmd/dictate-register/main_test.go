package main

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeHeadscale implements the few /api/v1 calls the service uses.
type fakeHeadscale struct {
	mu     sync.Mutex
	apiKey string
	users  map[string]hsUser // by id
	keys   map[string][]hsPreAuthKey
	nodes  []hsNode
	nextID int
	calls  []string
}

func newFake() *fakeHeadscale {
	return &fakeHeadscale{apiKey: "hs-api-secret", users: map[string]hsUser{}, keys: map[string][]hsPreAuthKey{}}
}

func (f *fakeHeadscale) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = append(f.calls, r.Method+" "+r.URL.Path)
	if r.Header.Get("Authorization") != "Bearer "+f.apiKey {
		http.Error(w, "Unauthorized", 401)
		return
	}
	out := func(v any) { json.NewEncoder(w).Encode(v) }
	switch {
	case r.Method == "POST" && r.URL.Path == "/api/v1/user":
		var in struct{ Name string }
		json.NewDecoder(r.Body).Decode(&in)
		f.nextID++
		u := hsUser{ID: fmt.Sprint(f.nextID), Name: in.Name, CreatedAt: time.Now()}
		f.users[u.ID] = u
		out(map[string]any{"user": u})
	case r.Method == "GET" && r.URL.Path == "/api/v1/user":
		var list []hsUser
		for _, u := range f.users {
			if n := r.URL.Query().Get("name"); n == "" || n == u.Name {
				list = append(list, u)
			}
		}
		out(map[string]any{"users": list})
	case r.Method == "DELETE" && strings.HasPrefix(r.URL.Path, "/api/v1/user/"):
		delete(f.users, strings.TrimPrefix(r.URL.Path, "/api/v1/user/"))
		out(map[string]any{})
	case r.Method == "POST" && r.URL.Path == "/api/v1/preauthkey":
		var in struct {
			User       string
			Reusable   bool
			Ephemeral  bool
			Expiration time.Time
		}
		json.NewDecoder(r.Body).Decode(&in)
		if _, ok := f.users[in.User]; !ok {
			http.Error(w, "user not found", 404)
			return
		}
		f.nextID++
		k := hsPreAuthKey{ID: fmt.Sprint(f.nextID), Key: fmt.Sprintf("hskey-auth-%d-secret", f.nextID), Reusable: in.Reusable,
			Ephemeral: in.Ephemeral, Expiration: in.Expiration}
		f.keys[in.User] = append(f.keys[in.User], k)
		out(map[string]any{"preAuthKey": k})
	case r.Method == "GET" && r.URL.Path == "/api/v1/node":
		var list []hsNode
		for _, n := range f.nodes {
			if u := r.URL.Query().Get("user"); u == "" || u == n.User.Name {
				list = append(list, n)
			}
		}
		out(map[string]any{"nodes": list})
	case r.Method == "DELETE" && strings.HasPrefix(r.URL.Path, "/api/v1/node/"):
		id := strings.TrimPrefix(r.URL.Path, "/api/v1/node/")
		var keep []hsNode
		for _, n := range f.nodes {
			if n.ID != id {
				keep = append(keep, n)
			}
		}
		f.nodes = keep
		out(map[string]any{})
	default:
		http.Error(w, "not found", 404)
	}
}

func testService(t *testing.T, f *fakeHeadscale, mod func(*config)) (*service, *httptest.Server) {
	hs := httptest.NewServer(f)
	t.Cleanup(hs.Close)
	c := config{controlURL: "https://net.example.eu", pcTTL: time.Hour, phoneTTL: 30 * time.Minute,
		perHour: 4, burst: 3, globalPerHour: 600, globalBurst: 60, maxUsers: 100, orphanAfter: 24 * time.Hour}
	if mod != nil {
		mod(&c)
	}
	s, err := newService(c, &headscaleAPI{base: hs.URL, apiKey: f.apiKey, hc: hs.Client()}, []byte(strings.Repeat("k", 32)), t.Logf)
	if err != nil {
		t.Fatal(err)
	}
	return s, httptest.NewServer(s.routes())
}

func post(t *testing.T, url string, body any) (int, map[string]any) {
	t.Helper()
	var rd *strings.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rd = strings.NewReader(string(b))
	} else {
		rd = strings.NewReader("")
	}
	resp, err := http.Post(url, "application/json", rd)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var m map[string]any
	json.NewDecoder(resp.Body).Decode(&m)
	return resp.StatusCode, m
}

func TestRegisterCreatesAnonymousUserAndTwoSingleUseKeys(t *testing.T) {
	f := newFake()
	_, srv := testService(t, f, nil)
	defer srv.Close()
	code, m := post(t, srv.URL+"/v1/register", nil)
	if code != 201 {
		t.Fatalf("register: %d %v", code, m)
	}
	acct, _ := m["account"].(string)
	if !strings.HasPrefix(acct, "d-") || len(acct) != 22 || m["control_url"] != "https://net.example.eu" {
		t.Fatalf("bad answer: %v", m)
	}
	if m["pc_key"] == m["phone_key"] || m["pc_key"] == "" || m["account_secret"] == "" {
		t.Fatalf("keys: %v", m)
	}
	if len(f.users) != 1 {
		t.Fatalf("users = %v", f.users)
	}
	for _, u := range f.users {
		if u.Name != acct {
			t.Errorf("user name %q", u.Name)
		}
		ks := f.keys[u.ID]
		if len(ks) != 2 {
			t.Fatalf("keys = %v", ks)
		}
		for _, k := range ks {
			if k.Reusable || k.Ephemeral {
				t.Errorf("key must be single-use and persistent: %+v", k)
			}
		}
		if d := time.Until(ks[1].Expiration); d > 31*time.Minute || d < 25*time.Minute {
			t.Errorf("phone key lifetime %v", d)
		}
	}

	// A fresh phone key needs the account secret.
	if code, _ := post(t, srv.URL+"/v1/phone-key", map[string]string{"account": acct, "account_secret": "wrong"}); code != 403 {
		t.Errorf("wrong secret: %d", code)
	}
	if code, _ := post(t, srv.URL+"/v1/phone-key", map[string]string{"account": "d-other", "account_secret": m["account_secret"].(string)}); code != 403 {
		t.Errorf("secret of another account: %d", code)
	}
	code, pk := post(t, srv.URL+"/v1/phone-key", map[string]string{"account": acct, "account_secret": m["account_secret"].(string)})
	if code != 200 || pk["phone_key"] == "" {
		t.Errorf("phone-key: %d %v", code, pk)
	}

	// Forget deletes the nodes and the user.
	for id, u := range f.users {
		f.nodes = append(f.nodes, hsNode{ID: "n1", Name: "pc", User: u}, hsNode{ID: "n2", Name: "phone", User: u},
			hsNode{ID: "n3", Name: "someone-else", User: hsUser{ID: "99", Name: "d-other"}})
		_ = id
	}
	if code, _ := post(t, srv.URL+"/v1/forget", map[string]string{"account": acct, "account_secret": m["account_secret"].(string)}); code != 204 {
		t.Fatalf("forget: %d", code)
	}
	if len(f.users) != 0 || len(f.nodes) != 1 || f.nodes[0].ID != "n3" {
		t.Errorf("after forget: users %v nodes %v", f.users, f.nodes)
	}
	if code, _ := post(t, srv.URL+"/v1/phone-key", map[string]string{"account": acct, "account_secret": m["account_secret"].(string)}); code != 410 {
		t.Errorf("phone-key after forget: %d", code)
	}
}

func TestRegisterRateLimit(t *testing.T) {
	f := newFake()
	_, srv := testService(t, f, nil)
	defer srv.Close()
	codes := []int{}
	for i := 0; i < 5; i++ {
		c, _ := post(t, srv.URL+"/v1/register", nil)
		codes = append(codes, c)
	}
	if fmt.Sprint(codes) != "[201 201 201 429 429]" {
		t.Fatalf("codes = %v", codes)
	}
}

func TestMaxUsers(t *testing.T) {
	f := newFake()
	s, srv := testService(t, f, func(c *config) { c.maxUsers = 1; c.burst = 10 })
	defer srv.Close()
	s.sweep(t.Context())
	if c, _ := post(t, srv.URL+"/v1/register", nil); c != 201 {
		t.Fatal(c)
	}
	if c, _ := post(t, srv.URL+"/v1/register", nil); c != 503 {
		t.Fatalf("beyond max users: %d", c)
	}
}

func TestSweepRemovesOnlyOldAccountsWithoutDevices(t *testing.T) {
	f := newFake()
	s, srv := testService(t, f, nil)
	defer srv.Close()
	old := time.Now().Add(-48 * time.Hour)
	f.users["1"] = hsUser{ID: "1", Name: "d-old-unused", CreatedAt: old}
	f.users["2"] = hsUser{ID: "2", Name: "d-old-used", CreatedAt: old}
	f.users["3"] = hsUser{ID: "3", Name: "d-new-unused", CreatedAt: time.Now()}
	f.users["4"] = hsUser{ID: "4", Name: "admin", CreatedAt: old}
	f.nodes = []hsNode{{ID: "9", User: f.users["2"]}}
	n, err := s.sweep(t.Context())
	if err != nil || n != 1 {
		t.Fatalf("sweep = %d, %v", n, err)
	}
	if _, ok := f.users["1"]; ok {
		t.Error("old unused account kept")
	}
	if len(f.users) != 3 || s.userCount != 2 {
		t.Errorf("users %v count %d", f.users, s.userCount)
	}
}

func TestLimiter(t *testing.T) {
	now := time.Unix(1000, 0)
	l := newLimiter(4, 2, 100, 3)
	l.now = func() time.Time { return now }
	a := netip.MustParseAddr("203.0.113.5")
	b6 := netip.MustParseAddr("2001:db8:1:2::1")
	b6same := netip.MustParseAddr("2001:db8:1:2:ffff::9")
	ok := func(ip netip.Addr) bool { r, _ := l.allow(ip); return r }
	if !ok(a) || !ok(a) || ok(a) {
		t.Fatal("per-address burst of 2")
	}
	if !ok(b6) || ok(b6same) {
		t.Fatal("the IPv6 /64 is one client: burst 2 used up by a? (global is 3)")
	}
	// global burst 3 is used up now (a, a, b6)
	if r, why := l.allow(netip.MustParseAddr("198.51.100.1")); r || why != "global" {
		t.Fatalf("global limit: %v %q", r, why)
	}
	now = now.Add(time.Hour) // 4 per hour per client; global refills 100/h
	if !ok(a) || !ok(a) {
		t.Fatal("refill")
	}
	now = now.Add(24 * time.Hour)
	l.gc()
	if l.tracked() != 0 {
		t.Errorf("gc kept %d networks", l.tracked())
	}
}

func TestClientIPTrustsOnlyConfiguredProxies(t *testing.T) {
	s, srv := testService(t, newFake(), func(c *config) { c.trustedProxy = "172.16.0.0/12" })
	srv.Close()
	r := httptest.NewRequest("POST", "/v1/register", nil)
	r.Header.Set("X-Forwarded-For", "6.6.6.6, 203.0.113.7")
	r.RemoteAddr = "172.18.0.5:4444"
	if got := s.clientIP(r).String(); got != "203.0.113.7" {
		t.Errorf("behind proxy: %s", got)
	}
	r.RemoteAddr = "198.51.100.9:4444"
	if got := s.clientIP(r).String(); got != "198.51.100.9" {
		t.Errorf("direct client spoofing X-Forwarded-For: %s", got)
	}
}
