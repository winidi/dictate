package mobile

import (
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/winidi/dictatenet/node"
	"github.com/winidi/dictatenet/tlspin"
)

func TestParseInterfaces(t *testing.T) {
	got, err := ParseInterfaces("wlan0 30 1500 up,broadcast,multicast | 192.168.1.20/24 fe80::1/64\n" +
		"lo 1 65536 up,loopback | 127.0.0.1/8\n\nrmnet0 12 1400 up,p2p |\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 3 {
		t.Fatalf("got %d interfaces", len(got))
	}
	w := got[0]
	if w.Name != "wlan0" || w.Index != 30 || w.MTU != 1500 || w.Flags&net.FlagUp == 0 || w.IsLoopback() {
		t.Errorf("wlan0 parsed wrong: %+v", w.Interface)
	}
	addrs, _ := w.Addrs()
	if len(addrs) != 2 || !strings.HasPrefix(addrs[0].String(), "192.168.1.20/24") {
		t.Errorf("addrs = %v", addrs)
	}
	if !got[1].IsLoopback() {
		t.Error("lo not loopback")
	}
	if _, err := ParseInterfaces("broken"); err == nil {
		t.Error("broken line accepted")
	}
}

func TestRoundTripNeedsStart(t *testing.T) {
	if _, err := RoundTrip("GET", "http://x/health", "", nil, 100); err == nil {
		t.Error("RoundTrip without a node succeeded")
	}
	if IsRunning() || State() != "" {
		t.Error("not started but reported running")
	}
}

func TestSetPinnedPeers(t *testing.T) {
	good := "nodekey:" + strings.Repeat("ab", 32)
	if err := SetPinnedPeers(good + ", " + strings.Repeat("cd", 32)); err != nil {
		t.Fatal(err)
	}
	if len(pins) != 2 {
		t.Fatalf("pins = %v", pins)
	}
	if err := SetPinnedPeers("nodekey:1234"); err == nil {
		t.Error("short key accepted")
	}
	if err := SetPinnedPeers(""); err != nil || len(pins) != 0 {
		t.Errorf("clearing: %v %v", err, pins)
	}
	if !IsPinError("tailnet: the device at 100.64.0.1 is not the paired PC (different key)") || IsPinError("timeout") {
		t.Error("IsPinError")
	}
}

// A Dictate-like server with the PC's certificate, on 127.0.0.1; the client
// is the node's HTTP client over plain TCP instead of the tailnet, with the
// pins set through SetTLSPins as the app does.
func pinnedSetup(t *testing.T) (pcFP string, tlsURL string, plainURL string, hits *atomic.Int32) {
	t.Helper()
	hits = new(atomic.Int32)
	h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		io.WriteString(w, `{"status":"ok","auth":"`+r.Header.Get("Authorization")+`"}`)
	})
	cert, fp, _, err := tlspin.LoadOrCreate(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewUnstartedServer(h)
	srv.TLS = tlspin.ServerConfig(cert)
	srv.StartTLS()
	t.Cleanup(srv.Close)
	plain := httptest.NewServer(h) // the same host without TLS: must never be reached
	t.Cleanup(plain.Close)
	t.Cleanup(func() { SetTLSPins("") })
	return fp, srv.URL, plain.URL, hits
}

func testClient() *http.Client {
	var d net.Dialer
	return node.NewHTTPClient(d.DialContext, tlsPinFor, nil, 5*time.Second)
}

func get(t *testing.T, url string) (*Response, error) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return roundTrip(ctx, testClient(), "GET", url, "Authorization: Bearer dk_secret", nil)
}

func TestTLSPinMatches(t *testing.T) {
	fp, tlsURL, _, hits := pinnedSetup(t)
	if !strings.HasPrefix(tlsURL, "https://127.0.0.1:") {
		t.Fatal(tlsURL)
	}
	if err := SetTLSPins("127.0.0.1=" + strings.ToUpper(fp)); err != nil {
		t.Fatal(err)
	}
	r, err := get(t, tlsURL+"/health")
	if err != nil {
		t.Fatalf("right pin refused: %v", err)
	}
	if r.Status != 200 || !strings.Contains(string(r.Body), "dk_secret") || hits.Load() != 1 {
		t.Fatalf("status %d body %s hits %d", r.Status, r.Body, hits.Load())
	}
}

func TestTLSPinMismatchIsRefused(t *testing.T) {
	_, tlsURL, _, hits := pinnedSetup(t)
	_, other, _, _ := tlspin.LoadOrCreate(t.TempDir()) // a certificate the server does not have
	if err := SetTLSPins("127.0.0.1=" + other); err != nil {
		t.Fatal(err)
	}
	_, err := get(t, tlsURL+"/health")
	if err == nil {
		t.Fatal("wrong pin accepted")
	}
	if !IsPinError(err.Error()) || !node.IsTLSPinError(err) {
		t.Errorf("not reported as a pin error: %v", err)
	}
	if hits.Load() != 0 {
		t.Error("the request reached the server")
	}
	// The same server without a pin: normal verification, a self-signed
	// certificate is refused as well (no silent trust).
	SetTLSPins("")
	if _, err := get(t, tlsURL+"/health"); err == nil || IsPinError(err.Error()) {
		t.Errorf("unpinned self-signed: %v", err)
	}
}

func TestPlainHTTPToPinnedHostIsRefused(t *testing.T) {
	fp, _, plainURL, hits := pinnedSetup(t)
	if err := SetTLSPins("127.0.0.1=" + fp); err != nil {
		t.Fatal(err)
	}
	_, err := get(t, plainURL+"/health")
	var pe *node.PlainHTTPError
	if !errors.As(err, &pe) || !strings.Contains(err.Error(), "only https") {
		t.Fatalf("plain http to a pinned host: %v", err)
	}
	if hits.Load() != 0 {
		t.Error("plain http reached the server")
	}
	// Without the pin, plain http works as before (old codes).
	SetTLSPins("")
	if r, err := get(t, plainURL+"/health"); err != nil || r.Status != 200 {
		t.Fatalf("unpinned plain http: %v", err)
	}
}

func TestRedirectToPlainHTTPIsRefused(t *testing.T) {
	_, _, plainURL, hits := pinnedSetup(t)
	cert, _, _, _ := tlspin.LoadOrCreate(t.TempDir())
	redir := httptest.NewUnstartedServer(http.RedirectHandler(plainURL+"/health", http.StatusFound))
	redir.TLS = tlspin.ServerConfig(cert)
	redir.StartTLS()
	defer redir.Close()
	if err := SetTLSPins("127.0.0.1=" + tlspin.Fingerprint(cert.Leaf)); err != nil {
		t.Fatal(err)
	}
	_, err := get(t, redir.URL+"/")
	var pe *node.PlainHTTPError
	if !errors.As(err, &pe) || hits.Load() != 0 {
		t.Fatalf("redirect to plain http: %v hits %d", err, hits.Load())
	}
}

func TestSetTLSPinsParses(t *testing.T) {
	fp := "sha256:" + strings.Repeat("0f", 32)
	if err := SetTLSPins("Dictate-PC.example.ts.net.=" + fp + ",\n[fd7a:115c:a1e0::1]=" + fp); err != nil {
		t.Fatal(err)
	}
	if tlsPinFor("dictate-pc.example.ts.net") != fp || tlsPinFor("fd7a:115c:a1e0::1") != fp || tlsPinFor("other") != "" {
		t.Errorf("pins = %v", tlsPins)
	}
	for _, bad := range []string{"host=sha256:1234", "host", "=" + fp, "host=" + strings.Repeat("0f", 32)} {
		if err := SetTLSPins(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
	if err := SetTLSPins(""); err != nil || len(tlsPins) != 0 {
		t.Errorf("clearing: %v %v", err, tlsPins)
	}
}
