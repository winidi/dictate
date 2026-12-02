// Package tlspin is end-to-end TLS between the phone and the PC helper with
// the PC's certificate pinned in the join code.
//
// Node-key pinning (node/pin.go) checks the network map before and after a
// connection opens; a malicious coordination server could still swap the
// route in between. With TLS on top, only the holder of the PC's private key
// can complete the handshake (TLS 1.3: the server signs the handshake with
// the key of the certificate the client pinned), so whatever the
// coordination server does, it can neither read nor answer.
//
// The PC makes one self-signed ECDSA P-256 certificate at first start
// (valid 20 years, kept in its state directory) and puts its fingerprint in
// the join code:
//
//	tls=sha256:<64 lowercase hex>   SHA-256 over the certificate's SubjectPublicKeyInfo (DER)
//
// The client accepts exactly that public key: no CA, no host name, no
// expiry check (the pin is the whole trust decision).
package tlspin

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/pem"
	"errors"
	"fmt"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// CertFile is the certificate and its private key (PEM) in the state directory.
const CertFile = "dictate-tls.pem"

// Validity of a new certificate. The client does not check it; it only
// keeps other TLS stacks from rejecting the certificate outright.
const Validity = 20 * 365 * 24 * time.Hour

// HandshakeTimeout bounds a handshake on either side.
const HandshakeTimeout = 10 * time.Second

// Prefix of a fingerprint.
const Prefix = "sha256:"

// Fingerprint of a certificate: "sha256:" + lowercase hex of SHA-256 over
// its SubjectPublicKeyInfo DER.
func Fingerprint(c *x509.Certificate) string {
	sum := sha256.Sum256(c.RawSubjectPublicKeyInfo)
	return Prefix + hex.EncodeToString(sum[:])
}

// ParseFingerprint normalises "sha256:<64 hex>" (any case, surrounding
// space) or returns an error.
func ParseFingerprint(s string) (string, error) {
	s = strings.ToLower(strings.TrimSpace(s))
	h, ok := strings.CutPrefix(s, Prefix)
	if !ok {
		return "", fmt.Errorf("tlspin: fingerprint must start with %s", Prefix)
	}
	if len(h) != 64 {
		return "", errors.New("tlspin: fingerprint must have 64 hex digits")
	}
	if _, err := hex.DecodeString(h); err != nil {
		return "", errors.New("tlspin: fingerprint is not hex")
	}
	return Prefix + h, nil
}

// Short is the fingerprint cut to "sha256:" plus 12 hex digits, for messages.
func Short(fp string) string {
	if len(fp) > len(Prefix)+12 {
		return fp[:len(Prefix)+12] + "…"
	}
	return fp
}

// NormHost is how pinned hosts are compared: lower case, no trailing dot,
// no IPv6 brackets.
func NormHost(h string) string {
	return strings.Trim(strings.TrimSuffix(strings.ToLower(strings.TrimSpace(h)), "."), "[]")
}

// LoadOrCreate returns the certificate in dir/CertFile, making it (mode
// 0600, written atomically) when there is none yet. created reports a new
// one. A file that exists but cannot be used is an error, never silently
// replaced: a new certificate breaks every paired phone.
func LoadOrCreate(dir string) (cert tls.Certificate, fingerprint string, created bool, err error) {
	path := filepath.Join(dir, CertFile)
	data, err := os.ReadFile(path)
	switch {
	case err == nil:
		cert, fingerprint, err = parse(data)
		if err != nil {
			return tls.Certificate{}, "", false, fmt.Errorf("tlspin: %s: %w (delete it to make a new one; phones must then be paired again)", path, err)
		}
		return cert, fingerprint, false, nil
	case !errors.Is(err, os.ErrNotExist):
		return tls.Certificate{}, "", false, fmt.Errorf("tlspin: %w", err)
	}
	data, err = generate(time.Now())
	if err != nil {
		return tls.Certificate{}, "", false, err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return tls.Certificate{}, "", false, err
	}
	tmp, err := os.CreateTemp(dir, CertFile+".tmp-*")
	if err != nil {
		return tls.Certificate{}, "", false, err
	}
	// CreateTemp makes the file 0600. (Windows only knows a read-only bit:
	// there the state directory's ACL, node.PrepareStateDir, keeps it private.)
	tmpName := tmp.Name()
	defer os.Remove(tmpName) // no-op after the rename
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return tls.Certificate{}, "", false, err
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return tls.Certificate{}, "", false, err
	}
	if err := tmp.Close(); err != nil {
		return tls.Certificate{}, "", false, err
	}
	if err := os.Rename(tmpName, path); err != nil {
		return tls.Certificate{}, "", false, err
	}
	os.Chmod(path, 0o600)
	cert, fingerprint, err = parse(data)
	return cert, fingerprint, err == nil, err
}

func generate(now time.Time) ([]byte, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 127))
	if err != nil {
		return nil, err
	}
	tmpl := &x509.Certificate{
		SerialNumber:          serial,
		Subject:               pkix.Name{CommonName: "Dictate PC"},
		NotBefore:             now.Add(-time.Hour),
		NotAfter:              now.Add(Validity),
		KeyUsage:              x509.KeyUsageDigitalSignature,
		ExtKeyUsage:           []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		BasicConstraintsValid: true,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		return nil, err
	}
	pkcs8, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return nil, err
	}
	out := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	out = append(out, pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: pkcs8})...)
	return out, nil
}

func parse(data []byte) (tls.Certificate, string, error) {
	cert, err := tls.X509KeyPair(data, data)
	if err != nil {
		return tls.Certificate{}, "", err
	}
	leaf, err := x509.ParseCertificate(cert.Certificate[0])
	if err != nil {
		return tls.Certificate{}, "", err
	}
	cert.Leaf = leaf
	return cert, Fingerprint(leaf), nil
}

// ServerConfig: TLS 1.3 only, this certificate, no session tickets.
func ServerConfig(cert tls.Certificate) *tls.Config {
	return &tls.Config{
		MinVersion:             tls.VersionTLS13,
		Certificates:           []tls.Certificate{cert},
		SessionTicketsDisabled: true,
	}
}

// PinError: the server's certificate is not the pinned one.
type PinError struct {
	Addr string // host:port as dialled
	Want string // the pin
	Got  string // the certificate's fingerprint ("" = none sent)
}

func (e *PinError) Error() string {
	got := e.Got
	if got == "" {
		got = "none"
	}
	return fmt.Sprintf("tls: the server at %s is not the paired PC (certificate %s, expected %s)",
		e.Addr, Short(got), Short(e.Want))
}

// IsPinError reports whether err (or what it wraps) is a certificate pin mismatch.
func IsPinError(err error) bool {
	var pe *PinError
	return errors.As(err, &pe)
}

// ClientConfig accepts only a server whose leaf certificate has the public
// key pin (a normalised fingerprint), TLS 1.3 only. The usual chain and host
// name checks are off (InsecureSkipVerify): the pin replaces them, it is
// checked in VerifyPeerCertificate on every full handshake, and no session
// cache is set, so there is no resumption that would skip it. addr is only
// used in the error message.
func ClientConfig(pin, serverName, addr string) *tls.Config {
	return &tls.Config{
		MinVersion:         tls.VersionTLS13,
		ServerName:         serverName,
		InsecureSkipVerify: true,
		VerifyPeerCertificate: func(rawCerts [][]byte, _ [][]*x509.Certificate) error {
			if len(rawCerts) == 0 {
				return &PinError{Addr: addr, Want: pin}
			}
			leaf, err := x509.ParseCertificate(rawCerts[0])
			if err != nil {
				return fmt.Errorf("tls: the server at %s sent a broken certificate: %w", addr, err)
			}
			got := Fingerprint(leaf)
			if subtle.ConstantTimeCompare([]byte(got), []byte(pin)) != 1 {
				return &PinError{Addr: addr, Want: pin, Got: got}
			}
			return nil
		},
	}
}

// Client completes a pinned TLS handshake over raw (closing raw on failure).
func Client(ctx context.Context, raw net.Conn, pin, addr string) (*tls.Conn, error) {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		host = addr
	}
	sni := ""
	if net.ParseIP(strings.Trim(host, "[]")) == nil {
		sni = host
	}
	tc := tls.Client(raw, ClientConfig(pin, sni, addr))
	hctx, cancel := context.WithTimeout(ctx, HandshakeTimeout)
	defer cancel()
	if err := tc.HandshakeContext(hctx); err != nil {
		raw.Close()
		return nil, err
	}
	return tc, nil
}
