// Command dictate-net is Dictate's built-in network helper: a private
// tailnet node (tsnet, user space, no admin rights, no system VPN) that
// accepts connections on one tailnet port and forwards them to the Dictate
// server on 127.0.0.1:<target-port>. Nothing else on the PC is reachable.
//
// With --tls-port it also accepts TLS on a second tailnet port and forwards
// the plaintext to the same target: the phone pins this PC's certificate
// (fingerprint in the join code), so the coordination server can neither
// read nor answer even if it misroutes the PC's address. The certificate
// (self-signed ECDSA P-256, 20 years) is made at first start and kept in
// the state directory (dictate-tls.pem, 0600). The plain port stays for
// phones with older codes.
//
// It speaks JSON lines: events on stdout, commands on stdin. Logs (redacted)
// go to stderr. The auth key comes from the environment variable
// DICTATE_NET_AUTHKEY, never from the command line (other users can read
// command lines). When stdin closes (Dictate quit or crashed) it exits.
//
// Events:
//
//	{"event":"starting","version":"…","tailscale":"v1.x"}
//	{"event":"state","state":"NeedsLogin"}
//	{"event":"login_url","url":"https://login.tailscale.com/a/…"}
//	{"event":"tls","fingerprint":"sha256:<hex>","port":8443,"created":false}
//	     (--tls-port only, once the TLS port listens; before "running")
//	{"event":"running","name":"dictate-pc.example.ts.net","host":"dictate-pc","ips":[…],"tailnet":"…","port":8771,
//	 "node_key":"nodekey:<hex>",   (the key the phone pins; it goes into the join code)
//	 "tls_port":8443,"tls_fingerprint":"sha256:<hex>"}   (only while the TLS port listens)
//	{"event":"conn","peer":"phone.example.ts.net (anna@)","addr":"100.64.0.2:51234","tls":true}
//	{"event":"tls_refused","peer":"…","addr":"…","error":"tls handshake: …"}   (nothing forwarded)
//	{"event":"selfcheck","ok":true,"status":200}
//	{"event":"error","message":"…","fatal":false}
//	{"event":"logged_out"} / {"event":"stopped"}
//
// Commands: quit, logout, status, selfcheck (bare words or {"cmd":"…"}).
//
// # Client mode
//
// `dictate-net client` runs on a second PC: it joins the same tailnet as
// its own node and makes the workstation's Dictate server reachable on a
// local port, the desktop counterpart of the phone's embedded node (mobile/).
//
//	dictate-net client --dir <state dir> --target dictate-pc.example.ts.net:8443 \
//	    [--pin nodekey:<hex>] [--tls sha256:<hex>] [--local-port 8771] \
//	    [--hostname dictate-client] [--control-url <url>] [--ephemeral] [--verbose] [--upload-logs]
//
// Once the node runs it listens on 127.0.0.1:<local-port> only (0 = a free
// port, reported in "running"; never on other interfaces) and opens, for
// every local connection, one connection to --target through the tailnet;
// bytes are copied both ways until both ends close or 10 minutes pass
// without traffic. Only tailnet addresses are dialled, never the internet.
// With --pin the connection goes only to the peer holding that node key
// (checked against the network map before and after the dial, as on the
// phone); with --tls it is wrapped in TLS that accepts only the certificate
// with that fingerprint, and only the plaintext is exposed locally. A pin
// that does not match refuses the connection; there is no plain fallback.
// A failed dial closes the local connection without a byte. Every program
// of every user on this PC can connect to the local port (like the Dictate
// server's own 127.0.0.1 port), so it is as private as this PC is.
//
// Auth key, stdin/stdout and redacted stderr logs as above. Events (the
// shared ones as in server mode):
//
//	{"event":"starting","version":"…","tailscale":"v1.x","mode":"client"}
//	{"event":"state","state":"NeedsLogin"}
//	{"event":"login_url","url":"https://login.tailscale.com/a/…"}
//	{"event":"running","name":"dictate-client.example.ts.net","host":"dictate-client","ips":[…],"tailnet":"…",
//	 "node_key":"nodekey:<hex>","local_port":8771,"target":"dictate-pc.example.ts.net:8443"}
//	{"event":"dial_error","message":"…","pin":true}   (pin: refused by the node-key or the TLS pin)
//	{"event":"selfcheck","ok":true,"status":200,"url":"https://…/health","body":{…}}
//	     (body: the parsed /health JSON or null; on failure ok false, "message" and "pin")
//	{"event":"error","message":"…","fatal":false}
//	{"event":"logged_out"} / {"event":"stopped"}
//
// Commands: quit, logout, status (re-emits "running", or "state" and a
// pending "login_url"), selfcheck (GET /health on the target through the
// tailnet: https with the pinned certificate with --tls, else http).
package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/winidi/dictatenet/forward"
	"github.com/winidi/dictatenet/node"
	"github.com/winidi/dictatenet/tlspin"
)

const version = "0.1.0-prototype"

type out struct {
	mu  sync.Mutex
	enc *json.Encoder
}

func (o *out) send(v any) {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.enc.Encode(v)
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "probe" {
		runProbe(os.Args[2:])
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "client" {
		runClient(os.Args[2:])
		return
	}
	dir := flag.String("dir", "", "state directory (required)")
	hostname := flag.String("hostname", "dictate-pc", "node name in the tailnet")
	control := flag.String("control-url", "", "coordination server; empty = Tailscale")
	listenPort := flag.Int("listen-port", 8000, "tailnet port to accept connections on")
	tlsPort := flag.Int("tls-port", 0, "also accept TLS (pinned certificate) on this tailnet port; 0 = off")
	targetPort := flag.Int("target-port", 0, "local port on 127.0.0.1 to forward to (required)")
	ephemeral := flag.Bool("ephemeral", false, "register as an ephemeral node (tests)")
	uploadLogs := flag.Bool("upload-logs", false, "allow tsnet to upload debug logs to log.tailscale.com")
	verbose := flag.Bool("verbose", false, "print the backend's verbose logs to stderr")
	udpPort := flag.Uint("port", 41642, "UDP port for WireGuard (stable across restarts; 0 = random)")
	flag.Parse()

	o := &out{enc: json.NewEncoder(os.Stdout)}
	fail := func(format string, a ...any) {
		o.send(map[string]any{"event": "error", "message": fmt.Sprintf(format, a...), "fatal": true})
		os.Exit(2)
	}
	if *dir == "" || *targetPort <= 0 || *targetPort > 65535 || *listenPort <= 0 || *listenPort > 65535 ||
		*tlsPort < 0 || *tlsPort > 65535 || *tlsPort == *listenPort {
		fail("usage: dictate-net --dir <state dir> --target-port <port> [--listen-port <port>] [--tls-port <port>] [--control-url <url>]")
	}
	authKey := strings.TrimSpace(os.Getenv("DICTATE_NET_AUTHKEY"))
	os.Unsetenv("DICTATE_NET_AUTHKEY")

	red := node.NewRedactor(authKey)
	stderr := log.New(os.Stderr, "", log.LstdFlags)
	logf := func(line string) {
		if *verbose {
			stderr.Print(line)
		}
	}
	n, err := node.New(node.Config{
		Dir: *dir, Hostname: *hostname, ControlURL: *control, AuthKey: authKey,
		Ephemeral: *ephemeral, UploadLogs: *uploadLogs, Logf: logf, Port: uint16(*udpPort),
		// plain http control is only accepted on loopback (development);
		// its embedded relay is then plain HTTP too
		PlainDERP: strings.HasPrefix(*control, "http://"),
	})
	if err != nil {
		fail("%s", red.Redact(err.Error()))
	}
	o.send(map[string]any{"event": "starting", "version": version, "tailscale": node.TailscaleVersion()})

	var tlsCert tls.Certificate
	var tlsFP string
	var tlsCreated bool
	if *tlsPort > 0 {
		// The state directory gets its private ACL first (node.Start does the
		// same; the certificate's key must not be written before that).
		if err := node.PrepareStateDir(*dir); err != nil {
			var na *node.NoACLError
			if !errors.As(err, &na) {
				fail("%s", err)
			}
		}
		tlsCert, tlsFP, tlsCreated, err = tlspin.LoadOrCreate(*dir)
		if err != nil {
			fail("tls certificate: %s", err)
		}
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	target := net.JoinHostPort("127.0.0.1", strconv.Itoa(*targetPort))
	var listenOnce sync.Once
	tlsUp := false

	onConn := func(viaTLS bool) func(remote string, err error) {
		return func(remote string, err error) {
			wctx, wcancel := context.WithTimeout(ctx, 2*time.Second)
			who := n.WhoIs(wctx, remote)
			wcancel()
			var he *forward.HandshakeError
			if errors.As(err, &he) {
				o.send(map[string]any{"event": "tls_refused", "peer": who, "addr": remote, "error": err.Error()})
				stderr.Printf("tls handshake from %s %s failed: %v", who, remote, err)
				return
			}
			ev := map[string]any{"event": "conn", "peer": who, "addr": remote}
			if viaTLS {
				ev["tls"] = true
			}
			if err != nil {
				ev["error"] = "local server not answering: " + err.Error()
			}
			o.send(ev)
			stderr.Printf("conn from %s %s tls=%v", who, remote, viaTLS)
		}
	}

	startForwarding := func() {
		ln, err := n.Listen(*listenPort)
		if err != nil {
			o.send(map[string]any{"event": "error", "message": "listen on tailnet: " + err.Error(), "fatal": true})
			cancel()
			return
		}
		f := &forward.Forwarder{Target: target, OnConn: onConn(false)}
		go f.Serve(ctx, ln)
		if *tlsPort > 0 {
			tln, err := n.Listen(*tlsPort)
			if err != nil {
				// Not fatal: without the fingerprint Dictate hands out plain codes.
				o.send(map[string]any{"event": "error", "message": "listen on tailnet (tls): " + err.Error(), "fatal": false})
				return
			}
			tf := &forward.Forwarder{Target: target, TLS: tlspin.ServerConfig(tlsCert), OnConn: onConn(true)}
			go tf.Serve(ctx, tln)
			tlsUp = true
			o.send(map[string]any{"event": "tls", "fingerprint": tlsFP, "port": *tlsPort, "created": tlsCreated})
		}
	}

	err = n.Start(func(e node.Event) {
		if e.Kind == "running" {
			listenOnce.Do(startForwarding)
			ev := map[string]any{"event": "running", "name": e.Name, "host": e.Host, "ips": e.IPs,
				"tailnet": e.Tailnet, "port": *listenPort, "node_key": e.NodeKey}
			if tlsUp {
				ev["tls_port"], ev["tls_fingerprint"] = *tlsPort, tlsFP
			}
			o.send(ev)
			return
		}
		if e.Kind == "error" {
			o.send(map[string]any{"event": "error", "message": e.Message, "fatal": false})
			return
		}
		o.send(e)
	})
	if err != nil {
		fail("%s", red.Redact(err.Error()))
	}
	if n.Warning != "" {
		o.send(map[string]any{"event": "warning", "message": n.Warning})
	}

	commands := make(chan string)
	go func() {
		sc := bufio.NewScanner(os.Stdin)
		for sc.Scan() {
			commands <- sc.Text()
		}
		close(commands) // EOF: the parent is gone
	}()

	for {
		select {
		case line, ok := <-commands:
			if !ok {
				shutdown(n, o)
				return
			}
			switch parseCommand(line) {
			case "":
			case "quit":
				shutdown(n, o)
				return
			case "logout":
				lctx, lcancel := context.WithTimeout(ctx, 15*time.Second)
				err := n.Logout(lctx)
				lcancel()
				if err != nil {
					o.send(map[string]any{"event": "error", "message": "logout: " + red.Redact(err.Error()), "fatal": false})
				} else {
					o.send(map[string]any{"event": "logged_out"})
				}
				shutdown(n, o)
				return
			case "status":
				sctx, scancel := context.WithTimeout(ctx, 5*time.Second)
				st, err := n.Status(sctx)
				scancel()
				if err != nil {
					o.send(map[string]any{"event": "error", "message": red.Redact(err.Error()), "fatal": false})
				} else {
					st.LoginURL = n.LoginURL()
					o.send(map[string]any{"event": "status", "status": st})
				}
			case "selfcheck":
				go selfcheck(ctx, n, *listenPort, o)
			default:
				o.send(map[string]any{"event": "error", "message": "unknown command", "fatal": false})
			}
		case <-ctx.Done():
			shutdown(n, o)
			os.Exit(1)
		}
	}
}

func parseCommand(line string) string {
	line = strings.TrimSpace(line)
	if strings.HasPrefix(line, "{") {
		var c struct {
			Cmd string `json:"cmd"`
		}
		if json.Unmarshal([]byte(line), &c) == nil {
			return strings.ToLower(c.Cmd)
		}
		return "?"
	}
	return strings.ToLower(line)
}

// selfcheck asks this node's own tailnet address for /health, through the
// tailnet stack: proves the listener and the forwarding work.
func selfcheck(ctx context.Context, n *node.Node, port int, o *out) {
	sctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	st, err := n.Status(sctx)
	if err != nil || len(st.IPs) == 0 {
		o.send(map[string]any{"event": "selfcheck", "ok": false, "message": "no tailnet address yet"})
		return
	}
	url := fmt.Sprintf("http://%s/health", net.JoinHostPort(st.IPs[0], strconv.Itoa(port)))
	resp, err := n.HTTPClient(8 * time.Second).Get(url)
	if err != nil {
		o.send(map[string]any{"event": "selfcheck", "ok": false, "message": err.Error()})
		return
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	var parsed map[string]any
	json.Unmarshal(body, &parsed)
	o.send(map[string]any{"event": "selfcheck", "ok": resp.StatusCode == 200, "status": resp.StatusCode,
		"instance": parsed["instance"], "url": url})
}

func shutdown(n *node.Node, o *out) {
	done := make(chan struct{})
	go func() {
		n.Close()
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
	}
	o.send(map[string]any{"event": "stopped"})
}
