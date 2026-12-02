package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/winidi/dictatenet/node"
	"github.com/winidi/dictatenet/tlspin"
	"tailscale.com/types/key"
)

func TestClientFlags(t *testing.T) {
	nk := key.NewNode().Public().String()
	fp := "sha256:" + strings.Repeat("ab", 32)
	base := []string{"--dir", t.TempDir(), "--target", "dictate-pc.example.ts.net:8443"}
	bad := map[string][]string{
		"no target":           {"--dir", "x"},
		"no dir":              {"--target", "pc:8443"},
		"target without port": {"--dir", "x", "--target", "pc"},
		"target port 0":       {"--dir", "x", "--target", "pc:0"},
		"target port big":     {"--dir", "x", "--target", "pc:70000"},
		"target no host":      {"--dir", "x", "--target", ":8443"},
		"bad pin":             append(base, "--pin", "nodekey:1234"),
		"pin not hex":         append(base, "--pin", "nodekey:"+strings.Repeat("zz", 32)),
		"bad tls prefix":      append(base, "--tls", strings.Repeat("ab", 32)),
		"bad tls short":       append(base, "--tls", "sha256:abcd"),
		"local port neg":      append(base, "--local-port", "-1"),
		"local port big":      append(base, "--local-port", "65536"),
		"plain control":       append(base, "--control-url", "http://headscale.example.com"),
		"authkey flag":        append(base, "--authkey", "tskey-auth-xyz"),
		"stray argument":      append(base, "extra"),
		"empty hostname":      append(base, "--hostname", ""),
	}
	for name, args := range bad {
		if _, err := parseClientFlags(args); err == nil {
			t.Errorf("%s: accepted %q", name, args)
		}
	}

	c, err := parseClientFlags(append(base, "--pin", strings.ToUpper(nk[len("nodekey:"):]), "--tls", strings.ToUpper(fp),
		"--local-port", "0", "--control-url", "http://127.0.0.1:8080"))
	if err != nil {
		t.Fatal(err)
	}
	if c.pin != nk || c.tlsPin != fp || c.hostname != "dictate-client" || c.localPort != 0 || c.target != "dictate-pc.example.ts.net:8443" {
		t.Fatalf("parsed %+v", c)
	}
	if c, err := parseClientFlags(base); err != nil || c.pin != "" || c.tlsPin != "" {
		t.Fatalf("no pins: %+v %v", c, err)
	}
}

func TestListenLocalLoopbackOnly(t *testing.T) {
	ln, err := listenLocal(0)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	a := ln.Addr().(*net.TCPAddr)
	if !a.IP.Equal(net.IPv4(127, 0, 0, 1)) || a.Port == 0 {
		t.Fatalf("listening on %s, want 127.0.0.1:<port>", a)
	}
	// Not reachable on any other address of this machine.
	addrs, _ := net.InterfaceAddrs()
	for _, ia := range addrs {
		ipn, ok := ia.(*net.IPNet)
		if !ok || ipn.IP.IsLoopback() || ipn.IP.IsLinkLocalUnicast() {
			continue
		}
		c, err := net.DialTimeout("tcp", net.JoinHostPort(ipn.IP.String(), strconv.Itoa(a.Port)), time.Second)
		if err == nil {
			c.Close()
			t.Fatalf("local port reachable on %s", ipn.IP)
		}
	}
}

// echoServer answers every connection with what it reads, upper-cased
// (so a test sees that bytes went through the server). tlsCfg != nil: TLS.
func echoServer(t *testing.T, tlsCfg *tls.Config) (addr string, got chan []byte) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	if tlsCfg != nil {
		ln = tls.NewListener(ln, tlsCfg)
	}
	t.Cleanup(func() { ln.Close() })
	got = make(chan []byte, 8)
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				var seen bytes.Buffer
				buf := make([]byte, 32*1024)
				for {
					n, err := c.Read(buf)
					if n > 0 {
						seen.Write(buf[:n])
						c.Write(bytes.ToUpper(buf[:n]))
					}
					if err != nil {
						break
					}
				}
				got <- seen.Bytes()
			}(c)
		}
	}()
	return ln.Addr().String(), got
}

// loopDial stands in for the tailnet: whatever the target, it dials addr.
func loopDial(addr string) node.DialFunc {
	return func(ctx context.Context, network, _ string) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(ctx, network, addr)
	}
}

// startProxy runs p on a fresh loopback listener and returns its address
// and the dial_error events.
func startProxy(t *testing.T, p *proxy) (string, chan map[string]any) {
	t.Helper()
	events := make(chan map[string]any, 8)
	red := node.NewRedactor("tskey-auth-secret123")
	p.onDialError = func(err error) { events <- dialErrorEvent(err, red) }
	ln, err := listenLocal(0)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		p.serve(ctx, ln)
		close(done)
	}()
	t.Cleanup(func() {
		cancel()
		<-done
	})
	return ln.Addr().String(), events
}

// roundTrip writes msg to the local port, half-closes, and reads all.
func roundTrip(t *testing.T, local string, msg []byte) []byte {
	t.Helper()
	b, err := exchange(t, local, msg)
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	return b
}

// refused is roundTrip for a connection the proxy must drop: it returns
// what came back (a reset instead of EOF is fine: the proxy closed the
// connection with our bytes unread).
func refused(t *testing.T, local string, msg []byte) []byte {
	t.Helper()
	b, _ := exchange(t, local, msg)
	return b
}

func exchange(t *testing.T, local string, msg []byte) ([]byte, error) {
	t.Helper()
	c, err := net.Dial("tcp", local)
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(10 * time.Second))
	go func() {
		c.Write(msg)
		c.(*net.TCPConn).CloseWrite()
	}()
	return io.ReadAll(c)
}

func TestProxyCopiesBothWays(t *testing.T) {
	srv, got := echoServer(t, nil)
	local, events := startProxy(t, &proxy{target: "dictate-pc.example.ts.net:8771", dial: loopDial(srv)})
	msg := bytes.Repeat([]byte("hello dictate "), 20000) // 280 KB, several buffers
	if b := roundTrip(t, local, msg); !bytes.Equal(b, bytes.ToUpper(msg)) {
		t.Fatalf("got %d bytes back, want %d", len(b), len(msg))
	}
	if s := <-got; !bytes.Equal(s, msg) {
		t.Fatalf("server saw %d bytes, want %d", len(s), len(msg))
	}
	select {
	case e := <-events:
		t.Fatalf("unexpected %v", e)
	default:
	}
}

func TestProxyIdleTimeout(t *testing.T) {
	srv, _ := echoServer(t, nil)
	local, _ := startProxy(t, &proxy{target: "pc:8771", dial: loopDial(srv), idle: 200 * time.Millisecond})
	c, err := net.Dial("tcp", local)
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(5 * time.Second))
	t0 := time.Now()
	if _, err := io.ReadAll(c); err != nil {
		t.Fatalf("read: %v", err)
	}
	if d := time.Since(t0); d > 3*time.Second {
		t.Fatalf("idle connection closed only after %v", d)
	}
}

func TestProxyTLSPinned(t *testing.T) {
	cert, fp, _, err := tlspin.LoadOrCreate(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	srv, got := echoServer(t, tlspin.ServerConfig(cert))
	local, events := startProxy(t, &proxy{target: "dictate-pc.example.ts.net:8443", tlsPin: fp, dial: loopDial(srv)})
	// Locally plaintext, upstream TLS: the echo server only speaks TLS.
	if b := roundTrip(t, local, []byte("ping")); string(b) != "PING" {
		t.Fatalf("got %q", b)
	}
	if s := <-got; string(s) != "ping" {
		t.Fatalf("server saw %q", s)
	}
	select {
	case e := <-events:
		t.Fatalf("unexpected %v", e)
	default:
	}
}

func TestProxyTLSPinMismatchRefused(t *testing.T) {
	cert, _, _, err := tlspin.LoadOrCreate(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	_, otherFP, _, err := tlspin.LoadOrCreate(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	srv, got := echoServer(t, tlspin.ServerConfig(cert))
	local, events := startProxy(t, &proxy{target: "pc:8443", tlsPin: otherFP, dial: loopDial(srv)})
	if b := refused(t, local, []byte("secret")); len(b) != 0 {
		t.Fatalf("got %q through a mismatched pin", b)
	}
	e := waitEvent(t, events)
	if e["event"] != "dial_error" || e["pin"] != true {
		t.Fatalf("event %v", e)
	}
	select {
	case s := <-got:
		if len(s) != 0 {
			t.Fatalf("server received %q", s)
		}
	case <-time.After(2 * time.Second):
	}
}

func TestProxyNodePinRefused(t *testing.T) {
	pinErr := &node.PinError{Addr: netip.MustParseAddr("100.64.0.9"), Want: []string{"nodekey:aaaa"}, Got: "nodekey:bbbb", Reason: "different key"}
	local, events := startProxy(t, &proxy{target: "pc:8771", dial: func(context.Context, string, string) (net.Conn, error) {
		return nil, pinErr
	}})
	if b := refused(t, local, []byte("x")); len(b) != 0 {
		t.Fatalf("got %q", b)
	}
	e := waitEvent(t, events)
	if e["event"] != "dial_error" || e["pin"] != true || !strings.Contains(e["message"].(string), "not the paired PC") {
		t.Fatalf("event %v", e)
	}

	// Any other failure: pin false, message redacted.
	local2, events2 := startProxy(t, &proxy{target: "pc:8771", dial: func(context.Context, string, string) (net.Conn, error) {
		return nil, errors.New("tailnet: not connected (key tskey-auth-secret123)")
	}})
	refused(t, local2, []byte("x"))
	e = waitEvent(t, events2)
	if e["pin"] != false || strings.Contains(e["message"].(string), "secret123") {
		t.Fatalf("event %v", e)
	}
}

func waitEvent(t *testing.T, ch chan map[string]any) map[string]any {
	t.Helper()
	select {
	case e := <-ch:
		return e
	case <-time.After(5 * time.Second):
		t.Fatal("no event")
		return nil
	}
}

func healthServer(t *testing.T, tlsCfg *tls.Config, body string) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	if tlsCfg != nil {
		ln = tls.NewListener(ln, tlsCfg)
	}
	s := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/health" {
			http.NotFound(w, r)
			return
		}
		io.WriteString(w, body)
	})}
	go s.Serve(ln)
	t.Cleanup(func() { s.Close() })
	return ln.Addr().String()
}

func TestSelfcheck(t *testing.T) {
	red := node.NewRedactor()
	ctx := context.Background()

	plain := healthServer(t, nil, `{"ok":true,"instance":"abc"}`)
	e := (&proxy{target: "dictate-pc:8771", dial: loopDial(plain)}).selfcheck(ctx, red)
	body, _ := e["body"].(map[string]any)
	if e["ok"] != true || e["status"] != 200 || body["instance"] != "abc" || e["url"] != "http://dictate-pc:8771/health" {
		t.Fatalf("plain: %v", e)
	}

	notJSON := healthServer(t, nil, "fine")
	e = (&proxy{target: "dictate-pc:8771", dial: loopDial(notJSON)}).selfcheck(ctx, red)
	if e["ok"] != true || e["body"] != nil {
		t.Fatalf("not json: %v", e)
	}

	cert, fp, _, err := tlspin.LoadOrCreate(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	secure := healthServer(t, tlspin.ServerConfig(cert), `{"ok":true}`)
	e = (&proxy{target: "dictate-pc.example.ts.net:8443", tlsPin: fp, dial: loopDial(secure)}).selfcheck(ctx, red)
	if e["ok"] != true || e["url"] != "https://dictate-pc.example.ts.net:8443/health" {
		t.Fatalf("tls: %v", e)
	}

	_, otherFP, _, _ := tlspin.LoadOrCreate(t.TempDir())
	e = (&proxy{target: "dictate-pc.example.ts.net:8443", tlsPin: otherFP, dial: loopDial(secure)}).selfcheck(ctx, red)
	if e["ok"] != false || e["pin"] != true {
		t.Fatalf("tls mismatch: %v", e)
	}
}

// The local listener never answers before the upstream is up: a client
// that writes first gets its bytes delivered once the dial succeeds.
func TestProxyClientSpeaksFirst(t *testing.T) {
	srv, _ := echoServer(t, nil)
	slow := func(ctx context.Context, network, a string) (net.Conn, error) {
		time.Sleep(100 * time.Millisecond)
		return loopDial(srv)(ctx, network, a)
	}
	local, _ := startProxy(t, &proxy{target: "pc:8771", dial: slow})
	c, err := net.Dial("tcp", local)
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(5 * time.Second))
	io.WriteString(c, "early\n")
	line, err := bufio.NewReader(c).ReadString('\n')
	if err != nil || line != "EARLY\n" {
		t.Fatalf("got %q %v", line, err)
	}
}
