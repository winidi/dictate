// Package forward copies TCP connections from a listener to one fixed
// local address. It never lets the caller choose the target: the tailnet
// side can reach exactly one port on 127.0.0.1, nothing else on the PC.
package forward

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"net"
	"sync"
	"time"
)

// Forwarder forwards every connection accepted on a listener to Target.
type Forwarder struct {
	Target string // "127.0.0.1:8771"
	// OnConn, if set, is told about each accepted connection (remote
	// "ip:port") and whether the local side answered.
	OnConn func(remote string, err error)
	// IdleTimeout closes a connection after this long without traffic in
	// either direction (0 = 10 minutes).
	IdleTimeout time.Duration
	// TLS, if set, terminates TLS on every accepted connection: the
	// handshake must complete (within HandshakeTimeout) before the target is
	// dialled, and only the plaintext reaches the target. A failed handshake
	// is reported to OnConn as a *HandshakeError.
	TLS *tls.Config

	wg sync.WaitGroup
}

// Serve accepts until ln is closed or ctx ends.
func (f *Forwarder) Serve(ctx context.Context, ln net.Listener) error {
	go func() {
		<-ctx.Done()
		ln.Close()
	}()
	for {
		c, err := ln.Accept()
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, net.ErrClosed) {
				f.wg.Wait()
				return nil
			}
			return err
		}
		f.wg.Add(1)
		go func() {
			defer f.wg.Done()
			f.handle(ctx, c)
		}()
	}
}

// HandshakeTimeout bounds the TLS handshake of an accepted connection.
const HandshakeTimeout = 10 * time.Second

// HandshakeError: a TLS connection whose handshake failed (a client that
// pins another certificate, an old TLS version, plain HTTP on the TLS port).
// Nothing was forwarded.
type HandshakeError struct{ Err error }

func (e *HandshakeError) Error() string { return fmt.Sprintf("tls handshake: %v", e.Err) }
func (e *HandshakeError) Unwrap() error { return e.Err }

func (f *Forwarder) handle(ctx context.Context, in net.Conn) {
	defer in.Close()
	remote := in.RemoteAddr().String()
	if f.TLS != nil {
		tc := tls.Server(in, f.TLS)
		hctx, cancel := context.WithTimeout(ctx, HandshakeTimeout)
		err := tc.HandshakeContext(hctx)
		cancel()
		if err != nil {
			if f.OnConn != nil {
				f.OnConn(remote, &HandshakeError{Err: err})
			}
			return
		}
		defer tc.Close() // close_notify, then the connection (in.Close after it is a no-op)
		in = tc
	}
	d := net.Dialer{Timeout: 5 * time.Second}
	out, err := d.DialContext(ctx, "tcp", f.Target)
	if f.OnConn != nil {
		f.OnConn(remote, err)
	}
	if err != nil {
		return
	}
	defer out.Close()
	Pipe(ctx, in, out, f.IdleTimeout)
}

// DefaultIdleTimeout is what an IdleTimeout of 0 means.
const DefaultIdleTimeout = 10 * time.Minute

// Pipe copies bytes both ways between a and b until both directions end,
// one ends and the other stays silent for idle, or ctx ends. A direction
// that reads nothing for idle ends (idle 0 = DefaultIdleTimeout). It does
// not close a or b; the caller does.
func Pipe(ctx context.Context, a, b net.Conn, idle time.Duration) {
	if idle == 0 {
		idle = DefaultIdleTimeout
	}
	done := make(chan struct{}, 2)
	pipe := func(dst, src net.Conn) {
		buf := make([]byte, 32*1024)
		for {
			src.SetReadDeadline(time.Now().Add(idle))
			n, rerr := src.Read(buf)
			if n > 0 {
				dst.SetWriteDeadline(time.Now().Add(idle))
				if _, werr := dst.Write(buf[:n]); werr != nil {
					break
				}
			}
			if rerr != nil {
				break
			}
		}
		if cw, ok := dst.(interface{ CloseWrite() error }); ok {
			cw.CloseWrite()
		}
		done <- struct{}{}
	}
	go pipe(b, a)
	go pipe(a, b)
	select {
	case <-done:
		// one direction ended; give the other a moment to drain
		select {
		case <-done:
		case <-time.After(idle):
		case <-ctx.Done():
		}
	case <-ctx.Done():
	}
}
