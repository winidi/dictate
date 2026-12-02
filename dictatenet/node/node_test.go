package node

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/winidi/dictatenet/forward"
	"tailscale.com/net/netns"
	"tailscale.com/tailcfg"
	"tailscale.com/tstest/integration"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/logger"
)

func TestRedact(t *testing.T) {
	r := NewRedactor("my-secret-headscale-key")
	cases := map[string]string{
		"using key my-secret-headscale-key now":                       "using key <redacted> now",
		"key tskey-auth-kAbc123CNTRL-xyz789 used":                     "key tskey-<redacted> used",
		"go to: https://login.tailscale.com/a/1a2b3c4d5e6f":           "go to: https://login.tailscale.com/a/<redacted>",
		"open https://hs.example/register/abc_DEF-123":                "open https://hs.example/register/<redacted>",
		"privkey:0123456789abcdef":                                    "privkey:<redacted>",
		`{"AuthKey":"whatever-it-is"}`:                                `{"AuthKey":"<redacted>"}`,
		"legacy 0123456789abcdef0123456789abcdef0123456789abcdef end": "legacy <redacted-key> end",
		"nodekey:abcd1234 is fine":                                    "nodekey:abcd1234 is fine",
	}
	for in, want := range cases {
		if got := r.Redact(in); got != want {
			t.Errorf("Redact(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestCheckControlURL(t *testing.T) {
	ok := []string{"https://hs.example.com", "https://controlplane.tailscale.com", "http://127.0.0.1:8080",
		"http://localhost:8080/", "http://[::1]:8080"}
	bad := []string{"http://hs.example.com", "http://192.168.1.5:8080", "ftp://x", "hs.example.com"}
	for _, u := range ok {
		if err := CheckControlURL(u); err != nil {
			t.Errorf("%s: %v", u, err)
		}
	}
	for _, u := range bad {
		if err := CheckControlURL(u); err == nil {
			t.Errorf("%s: accepted", u)
		}
	}
}

func TestLogsDirStaysInsideTheStateDir(t *testing.T) {
	d := filepath.Join("x", "state")
	if got := LogsDir(d); filepath.Dir(got) != d {
		t.Fatalf("LogsDir(%q) = %q", d, got)
	}
}

func TestNewNeedsDirAndHost(t *testing.T) {
	if _, err := New(Config{Hostname: "x"}); err == nil {
		t.Error("no dir accepted")
	}
	if _, err := New(Config{Dir: t.TempDir()}); err == nil {
		t.Error("no hostname accepted")
	}
	if _, err := New(Config{Dir: t.TempDir(), Hostname: "x", ControlURL: "http://evil.example"}); err == nil {
		t.Error("plain http control accepted")
	}
}

const goodKey = "dictate-test-key-0001"

func startControl(t *testing.T) string {
	netns.SetEnabled(false)
	t.Cleanup(func() { netns.SetEnabled(true) })
	derpMap := integration.RunDERPAndSTUN(t, logger.Discard, "127.0.0.1")
	control := &testcontrol.Server{
		DERPMap:        derpMap,
		DNSConfig:      &tailcfg.DNSConfig{Proxied: true},
		MagicDNSDomain: "tail-test.ts.net",
		RequireAuthKey: goodKey,
		Logf:           logger.Discard,
	}
	control.HTTPTestServer = httptest.NewUnstartedServer(control)
	control.HTTPTestServer.Start()
	t.Cleanup(control.HTTPTestServer.Close)
	return control.HTTPTestServer.URL
}

func startNode(t *testing.T, controlURL, host, key string) (*Node, chan Event) {
	t.Helper()
	n, err := New(Config{Dir: filepath.Join(t.TempDir(), host), Hostname: host, ControlURL: controlURL,
		AuthKey: key, Ephemeral: true})
	if err != nil {
		t.Fatal(err)
	}
	events := make(chan Event, 64)
	if err := n.Start(func(e Event) {
		select {
		case events <- e:
		default:
		}
	}); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { n.Close() })
	return n, events
}

func waitRunning(t *testing.T, events chan Event, d time.Duration) Event {
	t.Helper()
	deadline := time.After(d)
	for {
		select {
		case e := <-events:
			if e.Kind == "running" {
				return e
			}
		case <-deadline:
			t.Fatal("node did not reach Running")
		}
	}
}

// The whole desktop path in one process: a "PC" node forwards its tailnet
// port to a local HTTP server, a "phone" node in the same tailnet reaches
// it by MagicDNS name, a node with a wrong key never gets in, and the
// tailnet-only dialer refuses a non-tailnet address.
func TestEndToEndInProcess(t *testing.T) {
	if testing.Short() {
		t.Skip("starts a control server, DERP and three nodes")
	}
	controlURL := startControl(t)
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	local := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer dk_test" {
			http.Error(w, "invalid or missing token", 401)
			return
		}
		fmt.Fprint(w, `{"status":"ok"}`)
	}))
	defer local.Close()

	pc, pcEvents := startNode(t, controlURL, "dictate-pc", goodKey)
	pcUp := waitRunning(t, pcEvents, 30*time.Second)
	if !strings.HasPrefix(pcUp.Name, "dictate-pc.") || len(pcUp.IPs) == 0 {
		t.Fatalf("running event incomplete: %+v", pcUp)
	}
	ln, err := pc.Listen(8771)
	if err != nil {
		t.Fatal(err)
	}
	conns := make(chan string, 8)
	f := &forward.Forwarder{Target: strings.TrimPrefix(local.URL, "http://"), OnConn: func(remote string, err error) {
		conns <- pc.WhoIs(ctx, remote)
	}}
	go f.Serve(ctx, ln)

	phone, phoneEvents := startNode(t, controlURL, "dictate-phone", goodKey)
	waitRunning(t, phoneEvents, 30*time.Second)

	client := phone.HTTPClient(20 * time.Second)
	get := func(url, token string) (int, string, error) {
		req, _ := http.NewRequestWithContext(ctx, "GET", url, nil)
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		resp, err := client.Do(req)
		if err != nil {
			return 0, "", err
		}
		defer resp.Body.Close()
		b, _ := io.ReadAll(resp.Body)
		return resp.StatusCode, string(b), nil
	}
	var code int
	var body string
	for i := 0; i < 20; i++ { // the first packets may race the DERP handshake
		code, body, err = get("http://"+pcUp.Name+":8771/x", "dk_test")
		if err == nil {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}
	if err != nil || code != 200 || !strings.Contains(body, "ok") {
		t.Fatalf("phone -> pc: %d %q %v", code, body, err)
	}
	select {
	case who := <-conns:
		if !strings.HasPrefix(who, "dictate-phone") {
			t.Errorf("WhoIs = %q", who)
		}
	case <-time.After(5 * time.Second):
		t.Error("forwarder saw no connection")
	}
	// The token still matters behind the tunnel.
	if code, _, err := get("http://"+pcUp.Name+":8771/x", "wrong"); err != nil || code != 401 {
		t.Errorf("wrong token: %d %v", code, err)
	}
	// Only the forwarded port exists on the tailnet side.
	if _, _, err := get("http://"+pcUp.Name+":8772/x", "dk_test"); err == nil {
		t.Error("an unforwarded port answered")
	}
	// The tailnet-only dialer refuses the PC's loopback server directly.
	if _, err := phone.DialTailnet(ctx, "tcp", strings.TrimPrefix(local.URL, "http://")); err == nil {
		t.Error("DialTailnet reached a non-tailnet address")
	}

	// A node with a wrong key never runs.
	_, badEvents := startNode(t, controlURL, "intruder", "wrong-key-0000")
	deadline := time.After(8 * time.Second)
	for {
		select {
		case e := <-badEvents:
			if e.Kind == "running" {
				t.Fatal("node with a wrong key reached Running")
			}
			continue
		case <-deadline:
		}
		break
	}
}

func TestListenIsTailnetOnly(t *testing.T) {
	if testing.Short() {
		t.Skip()
	}
	controlURL := startControl(t)
	pc, events := startNode(t, controlURL, "pc2", goodKey)
	waitRunning(t, events, 30*time.Second)
	ln, err := pc.Listen(8790)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	// Nothing on the OS side: the port is not open on any local interface.
	if c, err := net.DialTimeout("tcp", "127.0.0.1:8790", time.Second); err == nil {
		c.Close()
		t.Fatal("tailnet listener is visible on 127.0.0.1")
	}
}
