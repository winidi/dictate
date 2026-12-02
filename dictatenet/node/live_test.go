package node

// Against the real "European stack" (server-eu, Docker): two anonymous
// accounts from dictate-register, a PC and a phone for each, real tsnet
// nodes. Skipped unless DICTATE_EU_REGISTER is set, e.g.
//
//	DICTATE_EU_REGISTER=http://127.0.0.1:18090 go test ./node -run TestLiveStack -v

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/winidi/dictatenet/forward"
)

type liveAccount struct {
	ControlURL string `json:"control_url"`
	Account    string `json:"account"`
	Secret     string `json:"account_secret"`
	PCKey      string `json:"pc_key"`
	PhoneKey   string `json:"phone_key"`
}

func register(t *testing.T, base string) liveAccount {
	t.Helper()
	resp, err := http.Post(base+"/v1/register", "application/json", nil)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var a liveAccount
	if resp.StatusCode != 201 {
		b, _ := io.ReadAll(resp.Body)
		t.Fatalf("register: %d %s", resp.StatusCode, b)
	}
	json.NewDecoder(resp.Body).Decode(&a)
	t.Cleanup(func() {
		b, _ := json.Marshal(map[string]string{"account": a.Account, "account_secret": a.Secret})
		if r, err := http.Post(base+"/v1/forget", "application/json", bytes.NewReader(b)); err == nil {
			r.Body.Close()
			t.Logf("forget %s: HTTP %d", a.Account, r.StatusCode)
		}
	})
	return a
}

func startLive(t *testing.T, control, host, key string) (*Node, Event) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), host)
	n, err := New(Config{Dir: dir, Hostname: host, ControlURL: control, AuthKey: key, Ephemeral: false, PlainDERP: true})
	if err != nil {
		t.Fatal(err)
	}
	ev := make(chan Event, 64)
	if err := n.Start(func(e Event) {
		select {
		case ev <- e:
		default:
		}
	}); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		n.Logout(ctx) // removes the node from Headscale
		cancel()
		n.Close()
	})
	return n, waitRunning(t, ev, 60*time.Second)
}

func TestLiveStack(t *testing.T) {
	base := os.Getenv("DICTATE_EU_REGISTER")
	if base == "" {
		t.Skip("DICTATE_EU_REGISTER not set")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()
	local := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"status":"ok","who":"pc-of-anna"}`)
	}))
	defer local.Close()

	anna := register(t, base)
	bob := register(t, base)
	t.Logf("accounts %s and %s on %s", anna.Account, bob.Account, anna.ControlURL)

	annaPC, annaPCUp := startLive(t, anna.ControlURL, "dictate-pc", anna.PCKey)
	ln, err := annaPC.Listen(8771)
	if err != nil {
		t.Fatal(err)
	}
	go (&forward.Forwarder{Target: strings.TrimPrefix(local.URL, "http://")}).Serve(ctx, ln)
	annaPhone, annaPhoneUp := startLive(t, anna.ControlURL, "dictate-phone", anna.PhoneKey)
	bobPC, bobPCUp := startLive(t, bob.ControlURL, "dictate-pc", bob.PCKey)
	bobPhone, _ := startLive(t, bob.ControlURL, "dictate-phone", bob.PhoneKey)
	t.Logf("anna pc %s %v %s", annaPCUp.Name, annaPCUp.IPs, ShortKeyString(annaPCUp.NodeKey))
	t.Logf("anna phone %s %v", annaPhoneUp.Name, annaPhoneUp.IPs)
	t.Logf("bob pc %s %v", bobPCUp.Name, bobPCUp.IPs)

	// The single-use phone key cannot be used twice.
	_, reuseEv := func() (*Node, chan Event) {
		n, _ := New(Config{Dir: filepath.Join(t.TempDir(), "reuse"), Hostname: "reuse", ControlURL: anna.ControlURL,
			AuthKey: anna.PhoneKey, Ephemeral: true, PlainDERP: true})
		ev := make(chan Event, 64)
		n.Start(func(e Event) { ev <- e })
		t.Cleanup(func() { n.Close() })
		return n, ev
	}()

	// Maps: each node sees only its own user's devices.
	peersOf := func(n *Node) []string {
		st, err := n.lc.Status(ctx)
		if err != nil {
			t.Fatal(err)
		}
		var out []string
		for _, p := range st.Peer {
			out = append(out, strings.TrimSuffix(p.DNSName, ".")+"@"+p.TailscaleIPs[0].String())
		}
		return out
	}
	time.Sleep(2 * time.Second)
	for name, n := range map[string]*Node{"anna-pc": annaPC, "anna-phone": annaPhone, "bob-pc": bobPC, "bob-phone": bobPhone} {
		t.Logf("peers of %s: %v", name, peersOf(n))
	}
	if p := peersOf(bobPC); len(p) != 1 || strings.Contains(strings.Join(p, " "), annaPCUp.IPs[0]) {
		t.Errorf("bob's PC sees %v", p)
	}
	if p := peersOf(annaPhone); len(p) != 1 || !strings.Contains(p[0], annaPCUp.IPs[0]) {
		t.Errorf("anna's phone sees %v", p)
	}

	get := func(n *Node, url string) (string, error) {
		req, _ := http.NewRequestWithContext(ctx, "GET", url, nil)
		c := n.HTTPClient(10 * time.Second)
		resp, err := c.Do(req)
		if err != nil {
			return "", err
		}
		defer resp.Body.Close()
		b, _ := io.ReadAll(resp.Body)
		return fmt.Sprintf("%d %s", resp.StatusCode, b), nil
	}
	byName := "http://" + annaPCUp.Name + ":8771/health"
	byIP := "http://" + annaPCUp.IPs[0] + ":8771/health"

	// 1. Anna's phone, pinned to Anna's PC: works, through our own relay.
	annaPhone.SetPinnedPeers([]string{annaPCUp.NodeKey})
	var body string
	for i := 0; i < 20; i++ {
		if body, err = get(annaPhone, byName); err == nil {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}
	if err != nil || !strings.HasPrefix(body, "200") {
		t.Fatalf("anna phone -> anna pc: %q %v", body, err)
	}
	t.Logf("OK  anna phone -> anna pc (pinned): %s", body)
	if st, err := annaPhone.lc.Status(ctx); err == nil {
		for _, p := range st.Peer {
			t.Logf("    path to %s: relay=%q direct=%q", p.HostName, p.Relay, p.CurAddr)
		}
	}

	// 2. Anna's phone pinned to the wrong key (e.g. Bob's PC): refused.
	annaPhone.SetPinnedPeers([]string{bobPCUp.NodeKey})
	if _, err := get(annaPhone, byName); err == nil || !IsPinError(err) {
		t.Errorf("pinned to bob's key: %v", err)
	} else {
		t.Logf("OK  wrong pinned key refused: %v", err)
	}

	// 3. Bob's phone and PC cannot reach Anna's PC: neither by name nor by IP.
	sctx, scancel := context.WithTimeout(ctx, 8*time.Second)
	_, err = bobPhone.DialTailnet(sctx, "tcp", annaPCUp.IPs[0]+":8771")
	scancel()
	if err == nil {
		t.Error("bob's phone reached anna's PC by IP")
	} else {
		t.Logf("OK  bob phone -> anna pc by IP: %v", err)
	}
	if _, err := get(bobPhone, byName); err == nil {
		t.Error("bob's phone reached anna's PC by name")
	} else {
		t.Logf("OK  bob phone -> anna pc by name: %v", err)
	}
	if _, err := get(bobPC, byIP); err == nil {
		t.Error("bob's PC reached anna's PC")
	} else {
		t.Logf("OK  bob pc -> anna pc by IP: %v", err)
	}

	// 4. The used phone key does not register a second device.
	deadline := time.After(10 * time.Second)
wait:
	for {
		select {
		case e := <-reuseEv:
			if e.Kind == "running" {
				t.Error("a used single-use key registered another device")
				break wait
			}
			if e.Kind == "error" {
				t.Logf("OK  reused phone key: %s", e.Message)
				break wait
			}
		case <-deadline:
			t.Log("OK  reused phone key: no registration within 10 s")
			break wait
		}
	}
}

// ShortKeyString shortens "nodekey:<hex>" for logs.
func ShortKeyString(s string) string {
	if len(s) > 16 {
		return s[:16]
	}
	return s
}
