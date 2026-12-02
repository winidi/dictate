package forward

import (
	"bufio"
	"context"
	"errors"
	"io"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/winidi/dictatenet/tlspin"
)

func TestForwardsToTargetOnly(t *testing.T) {
	// The "Dictate server": answers one line.
	srv, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer srv.Close()
	go func() {
		for {
			c, err := srv.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				defer c.Close()
				line, _ := bufio.NewReader(c).ReadString('\n')
				io.WriteString(c, "echo "+line)
			}(c)
		}
	}()
	front, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	conns := make(chan string, 4)
	f := &Forwarder{Target: srv.Addr().String(), OnConn: func(r string, err error) { conns <- r }}
	go f.Serve(ctx, front)

	c, err := net.Dial("tcp", front.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	io.WriteString(c, "hello\n")
	got, _ := bufio.NewReader(c).ReadString('\n')
	c.Close()
	if strings.TrimSpace(got) != "echo hello" {
		t.Fatalf("got %q", got)
	}
	select {
	case <-conns:
	case <-time.After(2 * time.Second):
		t.Fatal("OnConn not called")
	}
}

func TestTargetDownClosesConnection(t *testing.T) {
	// A port nobody listens on.
	l, _ := net.Listen("tcp", "127.0.0.1:0")
	dead := l.Addr().String()
	l.Close()
	front, _ := net.Listen("tcp", "127.0.0.1:0")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	errs := make(chan error, 1)
	f := &Forwarder{Target: dead, OnConn: func(r string, err error) { errs <- err }}
	go f.Serve(ctx, front)
	c, err := net.Dial("tcp", front.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	c.SetReadDeadline(time.Now().Add(3 * time.Second))
	if _, err := c.Read(make([]byte, 1)); err == nil {
		t.Fatal("expected the connection to be closed")
	}
	if e := <-errs; e == nil {
		t.Fatal("expected a dial error to be reported")
	}
}

func TestServeStopsWithContext(t *testing.T) {
	front, _ := net.Listen("tcp", "127.0.0.1:0")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	f := &Forwarder{Target: "127.0.0.1:1"}
	go func() { done <- f.Serve(ctx, front) }()
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("Serve did not return")
	}
}

func TestTLSIsTerminatedAndOnlyPlaintextForwarded(t *testing.T) {
	// The "Dictate server" counts its connections and echoes one line.
	srv, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer srv.Close()
	accepted := make(chan struct{}, 4)
	go func() {
		for {
			c, err := srv.Accept()
			if err != nil {
				return
			}
			accepted <- struct{}{}
			go func(c net.Conn) {
				defer c.Close()
				line, _ := bufio.NewReader(c).ReadString('\n')
				io.WriteString(c, "echo "+line)
			}(c)
		}
	}()
	dir := t.TempDir()
	cert, fp, _, err := tlspin.LoadOrCreate(dir)
	if err != nil {
		t.Fatal(err)
	}
	front, _ := net.Listen("tcp", "127.0.0.1:0")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	conns := make(chan error, 4)
	f := &Forwarder{Target: srv.Addr().String(), TLS: tlspin.ServerConfig(cert), OnConn: func(r string, err error) { conns <- err }}
	go f.Serve(ctx, front)
	addr := front.Addr().String()

	raw, _ := net.Dial("tcp", addr)
	tc, err := tlspin.Client(ctx, raw, fp, addr)
	if err != nil {
		t.Fatalf("pinned handshake: %v", err)
	}
	io.WriteString(tc, "hello\n")
	got, _ := bufio.NewReader(tc).ReadString('\n')
	tc.Close()
	if strings.TrimSpace(got) != "echo hello" {
		t.Fatalf("got %q", got)
	}
	if e := <-conns; e != nil {
		t.Fatalf("OnConn: %v", e)
	}
	<-accepted

	// A client pinning another certificate: refused, nothing reaches the target.
	_, other, _, _ := tlspin.LoadOrCreate(t.TempDir())
	raw, _ = net.Dial("tcp", addr)
	if _, err := tlspin.Client(ctx, raw, other, addr); !tlspin.IsPinError(err) {
		t.Fatalf("wrong pin: %v", err)
	}
	var he *HandshakeError
	if e := <-conns; !errors.As(e, &he) {
		t.Fatalf("OnConn got %v, want a handshake error", e)
	}
	// Plain text on the TLS port: refused as well.
	raw, _ = net.Dial("tcp", addr)
	io.WriteString(raw, "GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
	raw.SetReadDeadline(time.Now().Add(3 * time.Second))
	io.ReadAll(raw)
	raw.Close()
	if e := <-conns; !errors.As(e, &he) {
		t.Fatalf("plain http on the TLS port: %v", e)
	}
	select {
	case <-accepted:
		t.Fatal("a refused connection reached the target")
	case <-time.After(200 * time.Millisecond):
	}
}
