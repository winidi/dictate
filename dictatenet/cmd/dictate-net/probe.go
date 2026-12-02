package main

// The probe subcommand (`dictate-net probe …`) is a test client: it joins a tailnet as its own
// ephemeral tsnet node (key from DICTATE_NET_AUTHKEY), then sends HTTP
// requests through the tailnet and prints one JSON line per request. Used
// for the end-to-end and the negative tests (wrong key, removed node).
//
//	dictate-net probe --control-url http://127.0.0.1:8080 --dir D:\…\probe \
//	    --get http://dictate-pc:8771/health --get http://dictate-pc:8771/api/tokens
//
// As the phone with a TLS code: --pin nodekey:<hex> --tls-pin dictate-pc=sha256:<hex>
// --get https://dictate-pc:8443/health (plain http to that host is then refused).
//
// The bearer token comes from DICTATE_TOKEN.

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"math"
	"mime/multipart"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/winidi/dictatenet/node"
	"github.com/winidi/dictatenet/tlspin"
)

type multi []string

func (m *multi) String() string     { return strings.Join(*m, ",") }
func (m *multi) Set(v string) error { *m = append(*m, v); return nil }

func runProbe(args []string) {
	flag := flag.NewFlagSet("probe", flag.ExitOnError)
	dir := flag.String("dir", "", "state directory")
	control := flag.String("control-url", "", "coordination server")
	hostname := flag.String("hostname", "dictate-probe", "node name")
	wait := flag.Duration("wait", 45*time.Second, "how long to wait for Running")
	ephemeral := flag.Bool("ephemeral", true, "ephemeral node")
	keep := flag.Duration("keep", 0, "stay up this long after the requests (watch from elsewhere)")
	repeatFor := flag.Duration("repeat-for", 0, "repeat the requests for this long")
	interval := flag.Duration("interval", 3*time.Second, "pause between repeated rounds")
	pin := flag.String("pin", "", "only talk to the peer with this node key (nodekey:<hex>), as the phone does")
	var gets, posts, tlsPins multi
	flag.Var(&tlsPins, "tls-pin", "host=sha256:<hex>: that host only over https with this certificate, as the phone does (repeatable)")
	flag.Var(&gets, "get", "URL to GET (repeatable)")
	flag.Var(&posts, "post-wav", "URL to POST a generated 2 s WAV to as multipart 'file' (a dictation; repeatable)")
	flag.Parse(args)

	key := os.Getenv("DICTATE_NET_AUTHKEY")
	os.Unsetenv("DICTATE_NET_AUTHKEY")
	token := os.Getenv("DICTATE_TOKEN")
	enc := json.NewEncoder(os.Stdout)
	n, err := node.New(node.Config{Dir: *dir, Hostname: *hostname, ControlURL: *control, AuthKey: key, Ephemeral: *ephemeral,
		PlainDERP: strings.HasPrefix(*control, "http://")})
	if err == nil && *pin != "" {
		err = n.SetPinnedPeers([]string{*pin})
	}
	if err == nil && len(tlsPins) > 0 {
		m := map[string]string{}
		for _, e := range tlsPins {
			h, fp, _ := strings.Cut(e, "=")
			m[h] = fp
		}
		err = n.SetTLSPins(m)
	}
	if err != nil {
		enc.Encode(map[string]any{"event": "error", "message": err.Error()})
		os.Exit(2)
	}
	running := make(chan node.Event, 1)
	t0 := time.Now()
	err = n.Start(func(e node.Event) {
		if e.Kind == "running" {
			select {
			case running <- e:
			default:
			}
		}
		if e.Kind != "running" {
			enc.Encode(e)
		}
	})
	if err != nil {
		enc.Encode(map[string]any{"event": "error", "message": err.Error()})
		os.Exit(2)
	}
	defer n.Close()
	select {
	case e := <-running:
		enc.Encode(map[string]any{"event": "running", "name": e.Name, "ips": e.IPs, "node_key": e.NodeKey, "after_ms": time.Since(t0).Milliseconds()})
	case <-time.After(*wait):
		enc.Encode(map[string]any{"event": "timeout", "state": n.State(), "after_ms": time.Since(t0).Milliseconds()})
		os.Exit(3)
	}
	client := n.HTTPClient(8 * time.Second)
	until := time.Now().Add(*repeatFor)
	for round := 0; round == 0 || time.Now().Before(until); round++ {
		if round > 0 {
			time.Sleep(*interval)
		}
		for _, u := range gets {
			req, _ := http.NewRequestWithContext(context.Background(), "GET", u, nil)
			if token != "" {
				req.Header.Set("Authorization", "Bearer "+token)
			}
			t1 := time.Now()
			resp, err := client.Do(req)
			if err != nil {
				var plain *node.PlainHTTPError
				enc.Encode(map[string]any{"get": u, "error": err.Error(), "pin_mismatch": node.IsPinError(err),
					"tls_pin_mismatch": node.IsTLSPinError(err), "plain_http_refused": errors.As(err, &plain),
					"ms": time.Since(t1).Milliseconds(), "t": time.Now().Format("15:04:05")})
				continue
			}
			body, _ := io.ReadAll(io.LimitReader(resp.Body, 2048))
			resp.Body.Close()
			enc.Encode(map[string]any{"get": u, "status": resp.StatusCode, "body": strings.TrimSpace(string(body)), "tls": tlsInfo(resp),
				"ms": time.Since(t1).Milliseconds(), "t": time.Now().Format("15:04:05")})
		}
	}
	for _, u := range posts {
		var buf bytes.Buffer
		mw := multipart.NewWriter(&buf)
		fw, _ := mw.CreateFormFile("file", "probe.wav")
		fw.Write(wav(2 * time.Second))
		mw.WriteField("response_format", "text")
		mw.Close()
		size := buf.Len()
		req, _ := http.NewRequestWithContext(context.Background(), "POST", u, &buf)
		req.Header.Set("Content-Type", mw.FormDataContentType())
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		t1 := time.Now()
		resp, err := client.Do(req)
		if err != nil {
			enc.Encode(map[string]any{"post": u, "error": err.Error(), "pin_mismatch": node.IsPinError(err), "ms": time.Since(t1).Milliseconds()})
			continue
		}
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 2048))
		resp.Body.Close()
		enc.Encode(map[string]any{"post": u, "bytes": size, "status": resp.StatusCode, "body": strings.TrimSpace(string(body)), "ms": time.Since(t1).Milliseconds()})
	}
	if *keep > 0 {
		time.Sleep(*keep)
	}
	fmt.Fprintln(os.Stderr, "probe done")
}

// tlsInfo describes the connection a response came over ("" = plain http).
func tlsInfo(resp *http.Response) string {
	if resp.TLS == nil {
		return ""
	}
	s := tls.VersionName(resp.TLS.Version)
	if len(resp.TLS.PeerCertificates) > 0 {
		s += " " + tlspin.Fingerprint(resp.TLS.PeerCertificates[0])
	}
	return s
}

// wav is a 16 kHz mono 16-bit sine tone of length d (stands in for speech).
func wav(d time.Duration) []byte {
	const rate = 16000
	n := int(d.Seconds() * rate)
	var b bytes.Buffer
	w := func(v any) { binary.Write(&b, binary.LittleEndian, v) }
	b.WriteString("RIFF")
	w(uint32(36 + 2*n))
	b.WriteString("WAVEfmt ")
	w(uint32(16))
	w(uint16(1))
	w(uint16(1))
	w(uint32(rate))
	w(uint32(2 * rate))
	w(uint16(2))
	w(uint16(16))
	b.WriteString("data")
	w(uint32(2 * n))
	for i := 0; i < n; i++ {
		w(int16(8000 * math.Sin(2*math.Pi*440*float64(i)/rate)))
	}
	return b.Bytes()
}
