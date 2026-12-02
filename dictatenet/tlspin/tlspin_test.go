package tlspin

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/tls"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestLoadOrCreateKeepsTheCertificate(t *testing.T) {
	dir := t.TempDir()
	c1, fp1, created, err := LoadOrCreate(dir)
	if err != nil || !created {
		t.Fatalf("first: %v created=%v", err, created)
	}
	if !strings.HasPrefix(fp1, "sha256:") || len(fp1) != len("sha256:")+64 || strings.ToLower(fp1) != fp1 {
		t.Fatalf("fingerprint %q", fp1)
	}
	leaf := c1.Leaf
	if _, ok := leaf.PublicKey.(*ecdsa.PublicKey); !ok || leaf.PublicKey.(*ecdsa.PublicKey).Curve != elliptic.P256() {
		t.Errorf("not ECDSA P-256: %T", leaf.PublicKey)
	}
	if years := leaf.NotAfter.Sub(leaf.NotBefore).Hours() / 24 / 365; years < 19.9 {
		t.Errorf("valid %.1f years", years)
	}
	if runtime.GOOS != "windows" {
		st, _ := os.Stat(filepath.Join(dir, CertFile))
		if st.Mode().Perm() != 0o600 {
			t.Errorf("mode %v", st.Mode().Perm())
		}
	}
	_, fp2, created, err := LoadOrCreate(dir)
	if err != nil || created || fp2 != fp1 {
		t.Fatalf("second start: %v created=%v %s != %s", err, created, fp2, fp1)
	}
	// A broken file is an error, not a silent new certificate.
	os.WriteFile(filepath.Join(dir, CertFile), []byte("junk"), 0o600)
	if _, _, _, err := LoadOrCreate(dir); err == nil {
		t.Error("broken file accepted")
	}
}

func TestParseFingerprint(t *testing.T) {
	h := strings.Repeat("ab", 32)
	if fp, err := ParseFingerprint(" SHA256:" + strings.ToUpper(h) + " "); err != nil || fp != "sha256:"+h {
		t.Errorf("%q %v", fp, err)
	}
	for _, bad := range []string{h, "sha256:" + h[:62], "sha256:" + strings.Repeat("zz", 32), "sha1:" + h} {
		if _, err := ParseFingerprint(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}

// A TLS server with the certificate of dir on 127.0.0.1; returns its address.
func serve(t *testing.T, dir string) string {
	t.Helper()
	cert, _, _, err := LoadOrCreate(dir)
	if err != nil {
		t.Fatal(err)
	}
	ln, err := tls.Listen("tcp", "127.0.0.1:0", ServerConfig(cert))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				c.(*tls.Conn).Handshake()
				c.Write([]byte("hi"))
			}()
		}
	}()
	return ln.Addr().String()
}

func TestClientPin(t *testing.T) {
	dir := t.TempDir()
	addr := serve(t, dir)
	_, fp, _, _ := LoadOrCreate(dir)
	dial := func() net.Conn {
		c, err := net.DialTimeout("tcp", addr, 2*time.Second)
		if err != nil {
			t.Fatal(err)
		}
		return c
	}
	tc, err := Client(context.Background(), dial(), fp, addr)
	if err != nil {
		t.Fatalf("right pin: %v", err)
	}
	if v := tc.ConnectionState().Version; v != tls.VersionTLS13 {
		t.Errorf("version %x", v)
	}
	tc.Close()
	_, other, _, _ := LoadOrCreate(t.TempDir())
	_, err = Client(context.Background(), dial(), other, addr)
	if !IsPinError(err) || !strings.Contains(err.Error(), "is not the paired PC") {
		t.Fatalf("wrong pin: %v", err)
	}
}

func TestServerRefusesOldTLS(t *testing.T) {
	addr := serve(t, t.TempDir())
	c, err := tls.Dial("tcp", addr, &tls.Config{InsecureSkipVerify: true, MaxVersion: tls.VersionTLS12})
	if err == nil {
		c.Close()
		t.Fatal("TLS 1.2 accepted")
	}
}
