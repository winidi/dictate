package node

// Certificate pinning on top of key pinning (see tlspin): for a host with a
// TLS pin, requests go only over https, and the TLS handshake accepts only
// the pinned public key. Even if a coordination server swapped the route
// between the key check and the first byte (the window pin.go cannot close),
// the other end could not complete the handshake without the PC's private
// key: nothing readable leaves the phone, and no answer is accepted.

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"net"
	"net/http"
	"time"

	"github.com/winidi/dictatenet/tlspin"
)

// DialFunc opens a raw connection (the tailnet; plain TCP in tests).
type DialFunc func(ctx context.Context, network, address string) (net.Conn, error)

// ParseTLSPins checks and normalises host → fingerprint pairs.
func ParseTLSPins(pins map[string]string) (map[string]string, error) {
	out := make(map[string]string, len(pins))
	for h, fp := range pins {
		host := tlspin.NormHost(h)
		if host == "" {
			return nil, errors.New("node: TLS pin without a host")
		}
		norm, err := tlspin.ParseFingerprint(fp)
		if err != nil {
			return nil, fmt.Errorf("node: TLS pin for %s: %w", host, err)
		}
		out[host] = norm
	}
	return out, nil
}

// SetTLSPins pins the certificates of hosts (host → "sha256:<hex>"):
// requests to such a host must use https and reach exactly that public key;
// plain http to it is refused. Hosts are compared as written in the URL
// (name or address). nil or empty switches TLS pinning off.
func (n *Node) SetTLSPins(pins map[string]string) error {
	norm, err := ParseTLSPins(pins)
	if err != nil {
		return err
	}
	n.mu.Lock()
	n.tlsPins = norm
	n.mu.Unlock()
	return nil
}

// TLSPin is the pinned fingerprint for host ("" = none).
func (n *Node) TLSPin(host string) string {
	n.mu.Lock()
	defer n.mu.Unlock()
	return n.tlsPins[tlspin.NormHost(host)]
}

// PlainHTTPError: a plain-http request to a host whose certificate is pinned.
type PlainHTTPError struct{ Host string }

func (e *PlainHTTPError) Error() string {
	return fmt.Sprintf("tailnet: plain http to %s refused: its certificate is pinned, only https is allowed", e.Host)
}

// IsTLSPinError reports whether err is a certificate pin mismatch.
func IsTLSPinError(err error) bool { return tlspin.IsPinError(err) }

// NewHTTPClient is the node's HTTP client over dial: https to a host with a
// TLS pin (tlsPin(host) != "") is verified against that pin only, https to
// other hosts the usual way (system roots, host name); plain http to a
// pinned host is refused before anything is dialled. forceClose(r) true
// makes the request use a fresh connection (see Node.HTTPClient).
func NewHTTPClient(dial DialFunc, tlsPin func(host string) string, forceClose func() bool, timeout time.Duration) *http.Client {
	if tlsPin == nil {
		tlsPin = func(string) string { return "" }
	}
	tr := &http.Transport{
		DialContext: dial,
		DialTLSContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			host, _, err := net.SplitHostPort(addr)
			if err != nil {
				return nil, err
			}
			raw, err := dial(ctx, network, addr)
			if err != nil {
				return nil, err
			}
			if pin := tlsPin(host); pin != "" {
				return tlspin.Client(ctx, raw, pin, addr)
			}
			tc := tls.Client(raw, &tls.Config{ServerName: host, MinVersion: tls.VersionTLS12})
			hctx, cancel := context.WithTimeout(ctx, tlspin.HandshakeTimeout)
			defer cancel()
			if err := tc.HandshakeContext(hctx); err != nil {
				raw.Close()
				return nil, err
			}
			return tc, nil
		},
		Proxy:               nil,
		MaxIdleConns:        4,
		IdleConnTimeout:     60 * time.Second,
		TLSHandshakeTimeout: 10 * time.Second,
	}
	return &http.Client{Transport: pinAware{tr: tr, tlsPin: tlsPin, forceClose: forceClose}, Timeout: timeout}
}

type pinAware struct {
	tr         *http.Transport
	tlsPin     func(host string) string
	forceClose func() bool
}

// RoundTrip runs for every request, redirects included.
func (p pinAware) RoundTrip(r *http.Request) (*http.Response, error) {
	pinnedTLS := p.tlsPin(r.URL.Hostname()) != ""
	if pinnedTLS && r.URL.Scheme != "https" {
		if r.Body != nil {
			r.Body.Close()
		}
		return nil, &PlainHTTPError{Host: r.URL.Host}
	}
	if pinnedTLS || (p.forceClose != nil && p.forceClose()) {
		r = r.Clone(r.Context())
		r.Close = true // no reuse: each request dials and verifies afresh
	}
	return p.tr.RoundTrip(r)
}
