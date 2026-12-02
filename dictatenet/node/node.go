// Package node wraps a tsnet.Server for Dictate: one small, private tailnet
// node per program (the desktop helper, the Android app), with a state
// directory, an optional control URL (empty = Tailscale, otherwise e.g. a
// Headscale), an optional auth key, events for the UI and logs that never
// contain keys.
//
// The node runs entirely in user space (gVisor netstack): no TUN device, no
// admin rights, no system VPN. Other programs on the machine cannot use it;
// only this process can dial out through it or accept connections on it.
package node

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/envknob"
	"tailscale.com/ipn"
	"tailscale.com/net/tsaddr"
	"tailscale.com/tsnet"
	"tailscale.com/types/key"
)

// DefaultControlURL is what an empty ControlURL means.
const DefaultControlURL = "https://controlplane.tailscale.com"

// Config of one node. AuthKey is used only for the first registration;
// afterwards the node's identity lives in Dir and the key is ignored.
type Config struct {
	Dir        string // state directory, created 0700; holds the node's private keys
	Hostname   string // name shown in the admin console / headscale
	ControlURL string // "" = Tailscale's own control server
	AuthKey    string // optional pre-auth key (Tailscale tskey-auth-…, Headscale key)
	Ephemeral  bool   // node disappears from the tailnet when it goes offline (tests)
	// Port is the UDP port for WireGuard. A fixed port keeps this node's
	// direct address the same across restarts, so peers do not keep sending
	// to a dead port for ~6.5 s after a restart. Busy: tsnet falls back to
	// a random one. 0 = random.
	Port uint16
	// UploadLogs lets tsnet send its debug logs to log.tailscale.com.
	// Off by default: with a Headscale nothing should go to Tailscale Inc.
	UploadLogs bool
	// PlainDERP talks to the relay (DERP) over plain HTTP instead of TLS.
	// Only for a development server on loopback (http://127.0.0.1…, reached
	// through adb reverse): relayed packets are WireGuard-encrypted either
	// way, but the relay handshake and metadata would be in the clear.
	PlainDERP bool
	// Logf receives the backend's verbose log lines, already redacted.
	// nil discards them.
	Logf func(line string)
}

// Event is what the UI needs to know. Kind is one of:
//
//	state      State changed (NoState, NeedsLogin, Starting, Running, Stopped, NeedsMachineAuth)
//	login_url  LoginURL must be opened in a browser (interactive sign-in)
//	running    the node is up: Name, Host, IPs, Tailnet
//	error      Message; the backend reported a problem
type Event struct {
	Kind     string   `json:"event"`
	State    string   `json:"state,omitempty"`
	LoginURL string   `json:"url,omitempty"`
	Name     string   `json:"name,omitempty"`     // MagicDNS name, no trailing dot
	Host     string   `json:"host,omitempty"`     // short host name
	IPs      []string `json:"ips,omitempty"`      // tailnet addresses
	Tailnet  string   `json:"tailnet,omitempty"`  // tailnet / MagicDNS suffix
	NodeKey  string   `json:"node_key,omitempty"` // this node's WireGuard public key, for pinning
	Message  string   `json:"message,omitempty"`  // error text, redacted
}

// Status is a snapshot for status queries.
type Status struct {
	State    string   `json:"state"`
	LoginURL string   `json:"login_url,omitempty"`
	Name     string   `json:"name,omitempty"`
	Host     string   `json:"host,omitempty"`
	IPs      []string `json:"ips,omitempty"`
	Tailnet  string   `json:"tailnet,omitempty"`
	Suffix   string   `json:"magic_dns_suffix,omitempty"`
	NodeKey  string   `json:"node_key,omitempty"`
	Control  string   `json:"control"`
}

// Node is one running tsnet server.
type Node struct {
	cfg    Config
	srv    *tsnet.Server
	lc     *local.Client
	red    *Redactor
	ctx    context.Context
	cancel context.CancelFunc

	mu        sync.Mutex
	state     string
	loginURL  string
	lastEvent Event
	closed    bool
	pins      []key.NodePublic  // see pin.go; empty = no pinning
	tlsPins   map[string]string // see tlspins.go: host → certificate fingerprint

	// Warning is set by Start when the state directory could not be
	// made private (file system without ACLs).
	Warning string
}

// envKeysToClear are environment variables tsnet reads by itself. A stray
// TS_AUTHKEY or TS_CONTROL_URL in the user's environment must not silently
// put Dictate into somebody else's tailnet.
var envKeysToClear = []string{
	"TS_AUTHKEY", "TS_AUTH_KEY", "TS_CONTROL_URL", "TS_CLIENT_SECRET",
	"TS_CLIENT_ID", "TS_ID_TOKEN", "TS_AUDIENCE", "TSNET_FORCE_LOGIN",
}

// New checks the configuration; nothing starts yet.
func New(cfg Config) (*Node, error) {
	if cfg.Dir == "" {
		return nil, errors.New("node: a state directory is needed")
	}
	if cfg.Hostname == "" {
		return nil, errors.New("node: a host name is needed")
	}
	if cfg.ControlURL != "" {
		if err := CheckControlURL(cfg.ControlURL); err != nil {
			return nil, err
		}
	}
	return &Node{cfg: cfg, red: NewRedactor(cfg.AuthKey), state: "NoState"}, nil
}

// CheckControlURL accepts https URLs, and plain http only for loopback
// addresses (a Headscale reached through `adb reverse` or on the same PC):
// over plain http a man in the middle could hand out its own control key.
func CheckControlURL(u string) error {
	switch {
	case strings.HasPrefix(u, "https://"):
		return nil
	case strings.HasPrefix(u, "http://"):
		host := strings.TrimPrefix(u, "http://")
		host = strings.SplitN(host, "/", 2)[0]
		if h, _, err := net.SplitHostPort(host); err == nil {
			host = h
		}
		host = strings.Trim(host, "[]")
		if host == "localhost" {
			return nil
		}
		if ip, err := netip.ParseAddr(host); err == nil && ip.IsLoopback() {
			return nil
		}
		return fmt.Errorf("node: control URL must be https (plain http only for localhost): %s", u)
	default:
		return fmt.Errorf("node: control URL must start with https://: %s", u)
	}
}

// TailscaleVersion is the tailscale.com module version linked in.
func TailscaleVersion() string {
	if bi, ok := debug.ReadBuildInfo(); ok {
		for _, d := range bi.Deps {
			if d.Path == "tailscale.com" {
				if d.Replace != nil {
					return d.Replace.Version
				}
				return d.Version
			}
		}
	}
	return "unknown"
}

// Start brings the node up in the background and reports what happens to
// onEvent (called from a goroutine; never blocks the node for long).
func (n *Node) Start(onEvent func(Event)) error {
	for _, k := range envKeysToClear {
		os.Unsetenv(k)
	}
	if !n.cfg.UploadLogs {
		envknob.SetNoLogsNoSupport()
	}
	if n.cfg.PlainDERP {
		if err := CheckControlURL(n.cfg.ControlURL); err != nil || !strings.HasPrefix(n.cfg.ControlURL, "http://") {
			return errors.New("node: plain-HTTP relay only with a loopback http:// control URL")
		}
		envknob.Setenv("TS_DEBUG_USE_DERP_HTTP", "true")
	}
	logf := func(format string, a ...any) {
		if n.cfg.Logf != nil {
			n.cfg.Logf(n.red.Redact(fmt.Sprintf(format, a...)))
		}
	}
	if err := PrepareStateDir(n.cfg.Dir); err != nil {
		var na *NoACLError
		if !errors.As(err, &na) {
			return err
		}
		n.Warning = err.Error()
		logf("warning: %v", err)
	}
	// ipnlocal asks logpolicy.LogsDir() for a place of its own, independent
	// of Dir: %LOCALAPPDATA%\Tailscale on Windows (shared with a Tailscale
	// app!), and on Android nothing writable at all (it panics). Keep
	// everything inside our state directory.
	if err := os.Setenv("TS_LOGS_DIR", LogsDir(n.cfg.Dir)); err != nil {
		return err
	}
	if err := os.MkdirAll(LogsDir(n.cfg.Dir), 0o700); err != nil {
		return err
	}
	n.srv = &tsnet.Server{
		Dir:        n.cfg.Dir,
		Hostname:   n.cfg.Hostname,
		ControlURL: n.cfg.ControlURL,
		AuthKey:    n.cfg.AuthKey,
		Ephemeral:  n.cfg.Ephemeral,
		Port:       n.cfg.Port,
		Logf:       logf,
		UserLogf:   logf, // tsnet prints the login URL here; redacted like the rest
	}
	n.ctx, n.cancel = context.WithCancel(context.Background())
	if err := n.srv.Start(); err != nil {
		n.cancel()
		return fmt.Errorf("node: %s", n.red.Redact(err.Error()))
	}
	lc, err := n.srv.LocalClient()
	if err != nil {
		n.cancel()
		return err
	}
	n.lc = lc
	watcher, err := lc.WatchIPNBus(n.ctx, ipn.NotifyInitialState)
	if err != nil {
		n.cancel()
		return err
	}
	go n.watch(watcher, onEvent)
	return nil
}

func (n *Node) watch(w *local.IPNBusWatcher, onEvent func(Event)) {
	defer w.Close()
	emit := func(e Event) {
		n.mu.Lock()
		n.lastEvent = e
		n.mu.Unlock()
		if onEvent != nil {
			onEvent(e)
		}
	}
	for {
		note, err := w.Next()
		if err != nil {
			if n.ctx.Err() == nil {
				emit(Event{Kind: "error", Message: n.red.Redact(err.Error())})
			}
			return
		}
		if note.ErrMessage != nil {
			emit(Event{Kind: "error", Message: n.red.Redact(*note.ErrMessage)})
		}
		if note.BrowseToURL != nil && *note.BrowseToURL != "" {
			if n.cfg.AuthKey != "" {
				// With a key the node registers by itself; an interactive URL
				// would only send the person to a registration page.
				if n.cfg.Logf != nil {
					n.cfg.Logf(n.red.Redact("login URL ignored, an auth key is in use: " + *note.BrowseToURL))
				}
			} else {
				n.mu.Lock()
				n.loginURL = *note.BrowseToURL
				n.mu.Unlock()
				emit(Event{Kind: "login_url", LoginURL: *note.BrowseToURL})
			}
		}
		if note.State != nil {
			st := note.State.String()
			n.mu.Lock()
			n.state = st
			if st == "Running" {
				n.loginURL = ""
			}
			n.mu.Unlock()
			emit(Event{Kind: "state", State: st})
			if st == "Running" {
				if e, ok := n.runningEvent(); ok {
					emit(e)
				}
			}
			if st == "NeedsLogin" {
				// tsnet starts an interactive login by itself; the URL comes
				// either as BrowseToURL or only in the status.
				go n.pollLoginURL(emit)
			}
		}
		if note.SelfChange != nil {
			n.mu.Lock()
			running := n.state == "Running"
			n.mu.Unlock()
			if running {
				if e, ok := n.runningEvent(); ok {
					emit(e)
				}
			}
		}
	}
}

// pollLoginURL looks for the AuthURL in the status for a while: with tsnet
// it does not always arrive as a BrowseToURL notification.
func (n *Node) pollLoginURL(emit func(Event)) {
	if n.cfg.AuthKey != "" {
		return
	}
	for i := 0; i < 40 && n.ctx.Err() == nil; i++ {
		st, err := n.lc.StatusWithoutPeers(n.ctx)
		if err == nil {
			if st.BackendState != "NeedsLogin" {
				return
			}
			if st.AuthURL != "" {
				n.mu.Lock()
				known := n.loginURL == st.AuthURL
				n.loginURL = st.AuthURL
				n.mu.Unlock()
				if !known {
					emit(Event{Kind: "login_url", LoginURL: st.AuthURL})
				}
				return
			}
		}
		select {
		case <-n.ctx.Done():
			return
		case <-time.After(500 * time.Millisecond):
		}
	}
}

func (n *Node) runningEvent() (Event, bool) {
	ctx, cancel := context.WithTimeout(n.ctx, 5*time.Second)
	defer cancel()
	st, err := n.lc.StatusWithoutPeers(ctx)
	if err != nil || st.Self == nil {
		return Event{}, false
	}
	e := Event{Kind: "running", Name: strings.TrimSuffix(st.Self.DNSName, "."), Host: st.Self.HostName}
	if !st.Self.PublicKey.IsZero() {
		e.NodeKey = st.Self.PublicKey.String()
	}
	for _, ip := range st.TailscaleIPs {
		e.IPs = append(e.IPs, ip.String())
	}
	if st.CurrentTailnet != nil {
		e.Tailnet = st.CurrentTailnet.Name
		if e.Tailnet == "" {
			e.Tailnet = st.CurrentTailnet.MagicDNSSuffix
		}
	}
	if e.Tailnet == "" {
		e.Tailnet = st.MagicDNSSuffix
	}
	return e, true
}

// Status returns the current state with name and addresses.
func (n *Node) Status(ctx context.Context) (Status, error) {
	s := Status{Control: n.cfg.ControlURL}
	if s.Control == "" {
		s.Control = DefaultControlURL
	}
	if n.lc == nil {
		s.State = "NoState"
		return s, nil
	}
	st, err := n.lc.StatusWithoutPeers(ctx)
	if err != nil {
		return s, err
	}
	s.State = st.BackendState
	s.LoginURL = st.AuthURL
	s.Suffix = st.MagicDNSSuffix
	if st.Self != nil {
		s.Name = strings.TrimSuffix(st.Self.DNSName, ".")
		s.Host = st.Self.HostName
		if !st.Self.PublicKey.IsZero() {
			s.NodeKey = st.Self.PublicKey.String()
		}
	}
	for _, ip := range st.TailscaleIPs {
		s.IPs = append(s.IPs, ip.String())
	}
	if st.CurrentTailnet != nil {
		s.Tailnet = st.CurrentTailnet.Name
	}
	return s, nil
}

// State is the last backend state seen ("Running", "NeedsLogin", …).
func (n *Node) State() string {
	n.mu.Lock()
	defer n.mu.Unlock()
	return n.state
}

// LoginURL is the pending interactive sign-in URL, if any.
func (n *Node) LoginURL() string {
	n.mu.Lock()
	defer n.mu.Unlock()
	return n.loginURL
}

// Listen opens a TCP listener on the tailnet side only (no OS socket).
func (n *Node) Listen(port int) (net.Listener, error) {
	return n.srv.Listen("tcp", fmt.Sprintf(":%d", port))
}

// DialTailnet dials address through the tailnet and refuses anything that
// did not end up at a tailnet address: a name that the tailnet does not
// know must never fall back to the internet with a token in plain HTTP.
// With pinned peers (SetPinnedPeers) it only connects to those keys.
func (n *Node) DialTailnet(ctx context.Context, network, address string) (net.Conn, error) {
	if n.srv == nil {
		return nil, errors.New("node: not started")
	}
	if len(n.pinned()) > 0 {
		return n.dialPinned(ctx, network, address)
	}
	c, err := n.srv.Dial(ctx, network, address)
	if err != nil {
		return nil, err
	}
	if ap, perr := netip.ParseAddrPort(c.RemoteAddr().String()); perr != nil || !tsaddr.IsTailscaleIP(ap.Addr().Unmap()) {
		c.Close()
		return nil, fmt.Errorf("node: %s is not a tailnet address", address)
	}
	return c, nil
}

// HTTPClient returns a client whose connections go only through the tailnet.
// While peers are pinned, every request opens (and verifies) a new
// connection: a kept-alive connection would skip the check after a change
// of the network map. Hosts with a TLS pin (SetTLSPins) take only https,
// verified against the pinned certificate (tlspins.go).
func (n *Node) HTTPClient(timeout time.Duration) *http.Client {
	return NewHTTPClient(n.DialTailnet, n.TLSPin, func() bool { return len(n.pinned()) > 0 }, timeout)
}

// WhoIs names the tailnet peer behind a remote address ("ip:port").
func (n *Node) WhoIs(ctx context.Context, remote string) string {
	if n.lc == nil {
		return ""
	}
	w, err := n.lc.WhoIs(ctx, remote)
	if err != nil || w == nil || w.Node == nil {
		return ""
	}
	who := strings.TrimSuffix(w.Node.Name, ".")
	if w.UserProfile != nil && w.UserProfile.LoginName != "" {
		who += " (" + w.UserProfile.LoginName + ")"
	}
	return who
}

// Logout removes this node from the tailnet and forgets its keys; the
// next start needs a new key or sign-in.
func (n *Node) Logout(ctx context.Context) error {
	if n.lc == nil {
		return errors.New("node: not started")
	}
	return n.lc.Logout(ctx)
}

// Close shuts the node down; safe to call more than once.
func (n *Node) Close() error {
	n.mu.Lock()
	if n.closed {
		n.mu.Unlock()
		return nil
	}
	n.closed = true
	n.mu.Unlock()
	if n.cancel != nil {
		n.cancel()
	}
	if n.srv != nil {
		return n.srv.Close()
	}
	return nil
}

// Server exposes the tsnet server (tests, advanced use).
func (n *Node) Server() *tsnet.Server { return n.srv }

// LogsDir is where tsnet's own log state goes: inside the state directory.
func LogsDir(stateDir string) string { return filepath.Join(stateDir, "logs") }

// HomeDERPReady reports whether the node has picked its home DERP relay and
// already received from it. Before that, "Running" peers cannot answer this
// node yet (the relay drops their packets: PeerGoneNotHere), and the first
// TCP connection sits in SYN retransmits for several seconds.
func (n *Node) HomeDERPReady(ctx context.Context) bool {
	if n.srv == nil || n.State() != "Running" {
		return false
	}
	defer func() { recover() }()
	sys := n.srv.Sys()
	r := sys.MagicSock.Get().GetLastNetcheckReport(ctx)
	return r != nil && r.PreferredDERP != 0 && !sys.HealthTracker.Get().GetDERPRegionReceivedTime(r.PreferredDERP).IsZero()
}

// WaitReady waits until the node is Running and its home relay is
// connected, or ctx ends. It returns whether the node is Running (a relay
// that does not come up in time is not fatal: direct paths may work).
func (n *Node) WaitReady(ctx context.Context) bool {
	for {
		if n.HomeDERPReady(ctx) {
			return true
		}
		select {
		case <-ctx.Done():
			return n.State() == "Running"
		case <-time.After(25 * time.Millisecond):
		}
	}
}
