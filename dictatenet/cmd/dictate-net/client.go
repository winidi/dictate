package main

// The client subcommand (`dictate-net client …`) is the desktop counterpart
// of the phone's embedded node (mobile/): a second PC joins the same tailnet
// and reaches the workstation's Dictate server through a local port. See the
// header of main.go for the flags, events and commands.

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/winidi/dictatenet/forward"
	"github.com/winidi/dictatenet/node"
	"github.com/winidi/dictatenet/tlspin"
)

const clientUsage = "usage: dictate-net client --dir <state dir> --target <host:port> [--pin nodekey:<hex>] [--tls sha256:<hex>] [--local-port <port>] [--hostname <name>] [--control-url <url>]"

// dialBudget bounds one upstream connection: waiting for the node, the
// pinned dial (up to 4 s for the peer to appear) and the TLS handshake.
const dialBudget = 25 * time.Second

type clientConfig struct {
	dir        string
	hostname   string
	control    string
	target     string // host:port in the tailnet
	pin        string // "nodekey:<hex>" or ""
	tlsPin     string // "sha256:<hex>" or ""
	localPort  int
	udpPort    uint
	ephemeral  bool
	verbose    bool
	uploadLogs bool
}

// parseClientFlags reads and checks the client's command line. Errors are
// meant for the fatal error event (no secrets: the auth key is never a flag).
func parseClientFlags(args []string) (clientConfig, error) {
	var c clientConfig
	fs := flag.NewFlagSet("client", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	fs.StringVar(&c.dir, "dir", "", "state directory (required)")
	fs.StringVar(&c.hostname, "hostname", "dictate-client", "node name in the tailnet")
	fs.StringVar(&c.control, "control-url", "", "coordination server; empty = Tailscale")
	fs.StringVar(&c.target, "target", "", "the Dictate PC's tailnet address, host:port (required)")
	pin := fs.String("pin", "", "only connect to the peer with this node key (nodekey:<hex>)")
	tlsFP := fs.String("tls", "", "wrap every connection in TLS with this pinned certificate (sha256:<hex>)")
	fs.IntVar(&c.localPort, "local-port", 0, "port on 127.0.0.1 to accept local connections on; 0 = pick a free one")
	fs.UintVar(&c.udpPort, "port", 41644, "UDP port for WireGuard (stable across restarts; 0 = random)")
	fs.BoolVar(&c.ephemeral, "ephemeral", false, "register as an ephemeral node (tests)")
	fs.BoolVar(&c.verbose, "verbose", false, "print the backend's verbose logs to stderr")
	fs.BoolVar(&c.uploadLogs, "upload-logs", false, "allow tsnet to upload debug logs to log.tailscale.com")
	if err := fs.Parse(args); err != nil {
		return c, err
	}
	if fs.NArg() > 0 {
		return c, fmt.Errorf("unexpected argument %q", fs.Arg(0))
	}
	if c.dir == "" {
		return c, errors.New("--dir is required")
	}
	if strings.TrimSpace(c.hostname) == "" {
		return c, errors.New("--hostname must not be empty")
	}
	if c.control != "" {
		if err := node.CheckControlURL(c.control); err != nil {
			return c, err
		}
	}
	if c.target == "" {
		return c, errors.New("--target is required")
	}
	host, port, err := net.SplitHostPort(c.target)
	if err != nil || strings.TrimSpace(host) == "" {
		return c, fmt.Errorf("--target must be host:port: %q", c.target)
	}
	if p, err := strconv.Atoi(port); err != nil || p <= 0 || p > 65535 {
		return c, fmt.Errorf("--target port out of range: %q", port)
	}
	if *pin != "" {
		k, err := node.ParseNodeKey(*pin)
		if err != nil {
			return c, fmt.Errorf("--pin: %w", err)
		}
		c.pin = k.String()
	}
	if *tlsFP != "" {
		fp, err := tlspin.ParseFingerprint(*tlsFP)
		if err != nil {
			return c, fmt.Errorf("--tls: %w", err)
		}
		c.tlsPin = fp
	}
	if c.localPort < 0 || c.localPort > 65535 {
		return c, fmt.Errorf("--local-port out of range: %d", c.localPort)
	}
	if c.udpPort > 65535 {
		return c, fmt.Errorf("--port out of range: %d", c.udpPort)
	}
	return c, nil
}

// listenLocal opens the local side: loopback only, never all interfaces.
func listenLocal(port int) (net.Listener, error) {
	return net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
}

// proxy hands every local connection to the target through the tailnet.
type proxy struct {
	target string        // host:port in the tailnet
	tlsPin string        // "" = plain; otherwise only TLS to exactly this certificate
	dial   node.DialFunc // raw tailnet dial (pinned by the node when --pin is set)
	idle   time.Duration // 0 = forward.DefaultIdleTimeout
	// onDialError is told about every upstream connection that failed; the
	// local connection is closed without a byte.
	onDialError func(err error)
	// onConn, if set, is told about every connection that was set up.
	onConn func(local string)

	wg sync.WaitGroup
}

// dialUpstream opens one connection to the target: the raw tailnet dial,
// then, with a TLS pin, the pinned handshake. There is no plain fallback.
func (p *proxy) dialUpstream(ctx context.Context) (net.Conn, error) {
	raw, err := p.dial(ctx, "tcp", p.target)
	if err != nil {
		return nil, err
	}
	if p.tlsPin == "" {
		return raw, nil
	}
	return tlspin.Client(ctx, raw, p.tlsPin, p.target) // closes raw on failure
}

// serve accepts until ln is closed or ctx ends.
func (p *proxy) serve(ctx context.Context, ln net.Listener) error {
	go func() {
		<-ctx.Done()
		ln.Close()
	}()
	for {
		c, err := ln.Accept()
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, net.ErrClosed) {
				p.wg.Wait()
				return nil
			}
			return err
		}
		p.wg.Add(1)
		go func() {
			defer p.wg.Done()
			p.handle(ctx, c)
		}()
	}
}

func (p *proxy) handle(ctx context.Context, in net.Conn) {
	defer in.Close()
	dctx, cancel := context.WithTimeout(ctx, dialBudget)
	out, err := p.dialUpstream(dctx)
	cancel()
	if err != nil {
		if p.onDialError != nil {
			p.onDialError(err)
		}
		return
	}
	defer out.Close() // a TLS connection sends close_notify first
	if p.onConn != nil {
		p.onConn(in.RemoteAddr().String())
	}
	forward.Pipe(ctx, in, out, p.idle)
}

// isPinRefusal: the connection was refused because the peer is not the
// pinned node key or does not hold the pinned certificate.
func isPinRefusal(err error) bool {
	return node.IsPinError(err) || tlspin.IsPinError(err)
}

func dialErrorEvent(err error, red *node.Redactor) map[string]any {
	return map[string]any{"event": "dial_error", "message": red.Redact(err.Error()), "pin": isPinRefusal(err)}
}

// selfcheck asks the target for /health through the tailnet, the way the
// proxy connects: https verified against the pin with --tls (plain http to
// the target is then refused), plain http otherwise.
func (p *proxy) selfcheck(ctx context.Context, red *node.Redactor) map[string]any {
	host, _, _ := net.SplitHostPort(p.target)
	scheme := "http"
	if p.tlsPin != "" {
		scheme = "https"
	}
	pinFor := func(h string) string {
		if p.tlsPin != "" && tlspin.NormHost(h) == tlspin.NormHost(host) {
			return p.tlsPin
		}
		return ""
	}
	c := node.NewHTTPClient(p.dial, pinFor, func() bool { return true }, 15*time.Second)
	url := scheme + "://" + p.target + "/health"
	ev := map[string]any{"event": "selfcheck", "ok": false, "url": url}
	req, err := http.NewRequestWithContext(ctx, "GET", url, nil)
	if err != nil {
		ev["message"] = err.Error()
		return ev
	}
	resp, err := c.Do(req)
	if err != nil {
		ev["message"] = red.Redact(err.Error())
		ev["pin"] = isPinRefusal(err)
		return ev
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	var body any
	if json.Unmarshal(data, &body) != nil {
		body = nil
	}
	ev["ok"], ev["status"], ev["body"] = resp.StatusCode == 200, resp.StatusCode, body
	return ev
}

// nodeDialer is the proxy's raw dial over n: it waits a moment for the node
// and its home relay (as the phone does), then dials only tailnet addresses,
// and only the pinned peer when a pin is set (node.DialTailnet).
func nodeDialer(n *node.Node) node.DialFunc {
	return func(ctx context.Context, network, address string) (net.Conn, error) {
		if !n.HomeDERPReady(ctx) {
			wctx, wcancel := context.WithTimeout(ctx, 5*time.Second)
			ok := n.WaitReady(wctx)
			wcancel()
			if !ok {
				return nil, fmt.Errorf("tailnet: not connected (%s)", n.State())
			}
		}
		return n.DialTailnet(ctx, network, address)
	}
}

func runClient(args []string) {
	o := &out{enc: json.NewEncoder(os.Stdout)}
	fail := func(format string, a ...any) {
		o.send(map[string]any{"event": "error", "message": fmt.Sprintf(format, a...), "fatal": true})
		os.Exit(2)
	}
	cfg, err := parseClientFlags(args)
	if err != nil {
		fail("%s: %s", clientUsage, err)
	}
	authKey := strings.TrimSpace(os.Getenv("DICTATE_NET_AUTHKEY"))
	os.Unsetenv("DICTATE_NET_AUTHKEY")

	red := node.NewRedactor(authKey)
	stderr := log.New(os.Stderr, "", log.LstdFlags)
	logf := func(line string) {
		if cfg.verbose {
			stderr.Print(line)
		}
	}
	n, err := node.New(node.Config{
		Dir: cfg.dir, Hostname: cfg.hostname, ControlURL: cfg.control, AuthKey: authKey,
		Ephemeral: cfg.ephemeral, UploadLogs: cfg.uploadLogs, Logf: logf, Port: uint16(cfg.udpPort),
		// plain http control is only accepted on loopback (development);
		// its embedded relay is then plain HTTP too
		PlainDERP: strings.HasPrefix(cfg.control, "http://"),
	})
	if err == nil && cfg.pin != "" {
		err = n.SetPinnedPeers([]string{cfg.pin})
	}
	if err != nil {
		fail("%s", red.Redact(err.Error()))
	}
	o.send(map[string]any{"event": "starting", "version": version, "tailscale": node.TailscaleVersion(), "mode": "client"})

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	p := &proxy{
		target: cfg.target,
		tlsPin: cfg.tlsPin,
		dial:   nodeDialer(n),
		onDialError: func(err error) {
			o.send(dialErrorEvent(err, red))
			stderr.Printf("dial %s failed: %s", cfg.target, red.Redact(err.Error()))
		},
		onConn: func(local string) {
			stderr.Printf("conn %s -> %s tls=%v pin=%v", local, cfg.target, cfg.tlsPin != "", cfg.pin != "")
		},
	}

	var (
		listenOnce  sync.Once
		mu          sync.Mutex
		localPort   int // 0 until the local listener is up
		lastRunning map[string]any
	)
	startLocal := func() {
		ln, err := listenLocal(cfg.localPort)
		if err != nil {
			o.send(map[string]any{"event": "error", "message": "listen on 127.0.0.1: " + err.Error(), "fatal": true})
			cancel()
			return
		}
		mu.Lock()
		localPort = ln.Addr().(*net.TCPAddr).Port
		mu.Unlock()
		go p.serve(ctx, ln)
	}

	err = n.Start(func(e node.Event) {
		if e.Kind == "running" {
			listenOnce.Do(startLocal)
			mu.Lock()
			lp := localPort
			mu.Unlock()
			if lp == 0 {
				return // the listener failed; the fatal error is out
			}
			ev := map[string]any{"event": "running", "name": e.Name, "host": e.Host, "ips": e.IPs,
				"tailnet": e.Tailnet, "node_key": e.NodeKey, "local_port": lp, "target": cfg.target}
			mu.Lock()
			lastRunning = ev
			mu.Unlock()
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
				mu.Lock()
				ev := lastRunning
				mu.Unlock()
				st := n.State()
				if st == "Running" && ev != nil {
					o.send(ev)
					break
				}
				o.send(map[string]any{"event": "state", "state": st})
				if u := n.LoginURL(); u != "" && st == "NeedsLogin" {
					o.send(map[string]any{"event": "login_url", "url": u})
				}
			case "selfcheck":
				go func() {
					sctx, scancel := context.WithTimeout(ctx, 30*time.Second)
					defer scancel()
					o.send(p.selfcheck(sctx, red))
				}()
			default:
				o.send(map[string]any{"event": "error", "message": "unknown command", "fatal": false})
			}
		case <-ctx.Done():
			shutdown(n, o)
			os.Exit(1)
		}
	}
}
