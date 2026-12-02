package node

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/winidi/dictatenet/forward"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/net/netns"
	"tailscale.com/tailcfg"
	"tailscale.com/tstest/integration"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
	"tailscale.com/types/views"
)

func TestParseNodeKey(t *testing.T) {
	k := key.NewNode().Public()
	for _, s := range []string{k.String(), strings.TrimPrefix(k.String(), "nodekey:"), " " + strings.ToUpper(k.String()) + " "} {
		got, err := ParseNodeKey(s)
		if err != nil || got != k {
			t.Errorf("ParseNodeKey(%q) = %v, %v", s, got, err)
		}
	}
	for _, s := range []string{"", "nodekey:", "nodekey:abcd", "mkey:" + strings.Repeat("0", 64), "nodekey:" + strings.Repeat("0", 64)} {
		if _, err := ParseNodeKey(s); err == nil {
			t.Errorf("ParseNodeKey(%q) accepted", s)
		}
	}
}

func pfx(ss ...string) *views.Slice[netip.Prefix] {
	var out []netip.Prefix
	for _, s := range ss {
		out = append(out, netip.MustParsePrefix(s))
	}
	v := views.SliceOf(out)
	return &v
}

func TestCheckPeer(t *testing.T) {
	pc, attacker, other := key.NewNode().Public(), key.NewNode().Public(), key.NewNode().Public()
	self := key.NewNode().Public()
	x := netip.MustParseAddr("100.64.0.1")
	y := netip.MustParseAddr("100.64.0.9")
	me := netip.MustParseAddr("100.64.0.2")
	status := func(peers ...*ipnstate.PeerStatus) *ipnstate.Status {
		st := &ipnstate.Status{Self: &ipnstate.PeerStatus{PublicKey: self, TailscaleIPs: []netip.Addr{me}},
			Peer: map[key.NodePublic]*ipnstate.PeerStatus{}}
		for i, p := range peers {
			// distinct map keys even when a test reuses a public key
			st.Peer[key.NewNode().Public()] = p
			_ = i
		}
		return st
	}
	honest := &ipnstate.PeerStatus{PublicKey: pc, TailscaleIPs: []netip.Addr{x}, AllowedIPs: pfx("100.64.0.1/32")}
	cases := []struct {
		name   string
		st     *ipnstate.Status
		ip     netip.Addr
		reason string // "" = accepted
	}{
		{"honest map", status(honest, &ipnstate.PeerStatus{PublicKey: other, TailscaleIPs: []netip.Addr{y}, AllowedIPs: pfx("100.64.0.9/32")}), x, ""},
		{"address handed to another key", status(&ipnstate.PeerStatus{PublicKey: attacker, TailscaleIPs: []netip.Addr{x}, AllowedIPs: pfx("100.64.0.1/32")}), x, "different key"},
		{"owner right, route to attacker", status(
			&ipnstate.PeerStatus{PublicKey: pc, TailscaleIPs: []netip.Addr{x}},
			&ipnstate.PeerStatus{PublicKey: attacker, TailscaleIPs: []netip.Addr{y}, AllowedIPs: pfx("100.64.0.9/32", "100.64.0.1/32")}), x, "another key"},
		{"more specific route elsewhere", status(
			&ipnstate.PeerStatus{PublicKey: pc, TailscaleIPs: []netip.Addr{x}, AllowedIPs: pfx("100.64.0.0/24")},
			&ipnstate.PeerStatus{PublicKey: attacker, TailscaleIPs: []netip.Addr{y}, AllowedIPs: pfx("100.64.0.1/32")}), x, "another key"},
		{"same route twice", status(honest,
			&ipnstate.PeerStatus{PublicKey: attacker, TailscaleIPs: []netip.Addr{y}, AllowedIPs: pfx("100.64.0.1/32")}), x, "ambiguous"},
		{"two owners", status(honest, &ipnstate.PeerStatus{PublicKey: attacker, TailscaleIPs: []netip.Addr{x}}), x, "several devices"},
		{"unknown address", status(honest), netip.MustParseAddr("100.64.0.77"), "no device"},
		{"own address", status(honest), me, "itself"},
		{"internet address", status(honest), netip.MustParseAddr("192.168.1.10"), "not a tailnet"},
	}
	for _, c := range cases {
		k, err := checkPeer(c.st, c.ip, []key.NodePublic{pc})
		if c.reason == "" {
			if err != nil || k != pc {
				t.Errorf("%s: %v", c.name, err)
			}
			continue
		}
		if err == nil || !IsPinError(err) || !strings.Contains(err.Error(), c.reason) {
			t.Errorf("%s: err = %v, want a pin error with %q", c.name, err, c.reason)
		}
	}
}

func TestResolveUsesOnlyTheNetworkMap(t *testing.T) {
	pc := key.NewNode().Public()
	st := &ipnstate.Status{Peer: map[key.NodePublic]*ipnstate.PeerStatus{pc: {PublicKey: pc, DNSName: "dictate-pc.user.dictate.internal.",
		TailscaleIPs: []netip.Addr{netip.MustParseAddr("fd7a:115c:a1e0::1"), netip.MustParseAddr("100.64.0.1")}}}}
	for _, h := range []string{"dictate-pc.user.dictate.internal", "dictate-pc.user.dictate.internal.", "DICTATE-PC", "100.64.0.1"} {
		ip, err := resolve(st, h)
		if err != nil || ip.String() != "100.64.0.1" {
			t.Errorf("resolve(%q) = %v, %v", h, ip, err)
		}
	}
	if _, err := resolve(st, "example.com"); err == nil {
		t.Error("a name outside the tailnet resolved")
	}
}

// startControlServer is startControl with access to the control server, so
// a test can play a malicious coordination server.
func startControlServer(t *testing.T) *testcontrol.Server {
	derpMap := integration.RunDERPAndSTUN(t, logger.Discard, "127.0.0.1")
	control := &testcontrol.Server{
		DERPMap:        derpMap,
		DNSConfig:      &tailcfg.DNSConfig{Proxied: true},
		MagicDNSDomain: "tail-test.ts.net",
		RequireAuthKey: goodKey,
		Logf:           logger.Discard,
	}
	control.HTTPTestServer = httptest.NewUnstartedServer(control)
	control.HTTPTestServer.Start()
	t.Cleanup(control.HTTPTestServer.Close)
	return control
}

// The phone pins the PC's node key from the QR code. With the right key the
// request goes through; with a wrong key nothing is sent; and when the
// coordination server itself lies (hands the PC's name and address to an
// attacker node, or routes the PC's address to it), the phone refuses
// before opening a connection and the attacker sees nothing.
func TestPinnedPeer(t *testing.T) {
	if testing.Short() {
		t.Skip("starts a control server, DERP and three nodes")
	}
	netns.SetEnabled(false)
	t.Cleanup(func() { netns.SetEnabled(true) })
	control := startControlServer(t)
	controlURL := control.HTTPTestServer.URL
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()

	local := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"status":"ok"}`)
	}))
	defer local.Close()

	pc, pcEvents := startNode(t, controlURL, "dictate-pc", goodKey)
	pcUp := waitRunning(t, pcEvents, 30*time.Second)
	if !strings.HasPrefix(pcUp.NodeKey, "nodekey:") {
		t.Fatalf("running event has no node key: %+v", pcUp)
	}
	if got := pc.NodeKey(ctx); got != pcUp.NodeKey {
		t.Fatalf("NodeKey() = %q, event %q", got, pcUp.NodeKey)
	}
	ln, err := pc.Listen(8771)
	if err != nil {
		t.Fatal(err)
	}
	go (&forward.Forwarder{Target: strings.TrimPrefix(local.URL, "http://")}).Serve(ctx, ln)

	attacker, attackerEvents := startNode(t, controlURL, "attacker", goodKey)
	attackerUp := waitRunning(t, attackerEvents, 30*time.Second)
	var stolen atomic.Int32
	aln, err := attacker.Listen(8771)
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		for {
			c, err := aln.Accept()
			if err != nil {
				return
			}
			stolen.Add(1)
			c.Close()
		}
	}()

	phone, phoneEvents := startNode(t, controlURL, "dictate-phone", goodKey)
	phoneUp := waitRunning(t, phoneEvents, 30*time.Second)
	client := phone.HTTPClient(15 * time.Second)
	url := "http://" + pcUp.Name + ":8771/health"
	get := func() (int, error) {
		req, _ := http.NewRequestWithContext(ctx, "GET", url, nil)
		resp, err := client.Do(req)
		if err != nil {
			return 0, err
		}
		defer resp.Body.Close()
		io.Copy(io.Discard, resp.Body)
		return resp.StatusCode, nil
	}

	// 1. Right key.
	if err := phone.SetPinnedPeers([]string{pcUp.NodeKey}); err != nil {
		t.Fatal(err)
	}
	var code int
	for i := 0; i < 20; i++ {
		if code, err = get(); err == nil {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}
	if err != nil || code != 200 {
		t.Fatalf("pinned to the right key: %d %v", code, err)
	}
	t.Logf("right key: HTTP %d", code)

	// 2. Wrong key (a code from another PC, or a forged one).
	phone.SetPinnedPeers([]string{key.NewNode().Public().String()})
	if _, err := get(); err == nil || !IsPinError(err) {
		t.Fatalf("wrong pinned key: err = %v, want a pin error", err)
	} else {
		t.Logf("wrong key: %v", err)
	}
	phone.SetPinnedPeers([]string{pcUp.NodeKey})

	pcNode := control.Node(mustKey(t, pcUp.NodeKey))
	atNode := control.Node(mustKey(t, attackerUp.NodeKey))
	if pcNode == nil || atNode == nil {
		t.Fatal("control does not know the nodes")
	}
	phoneKey := mustKey(t, phoneUp.NodeKey)
	waitMap := func(cond func(*ipnstate.Status) bool) {
		t.Helper()
		for i := 0; i < 100; i++ {
			st, err := phone.lc.Status(ctx)
			if err == nil && cond(st) {
				return
			}
			time.Sleep(100 * time.Millisecond)
		}
		t.Fatal("the phone did not take the new network map")
	}

	// 3. Malicious server, variant A: the attacker node gets the PC's name
	// and addresses; the PC disappears from the phone's map.
	fake := atNode.Clone()
	fake.Name = pcNode.Name
	fake.Addresses = pcNode.Addresses
	fake.AllowedIPs = pcNode.Addresses
	if !control.AddRawMapResponse(phoneKey, &tailcfg.MapResponse{Peers: []*tailcfg.Node{fake}}) {
		t.Fatal("could not inject a map response")
	}
	waitMap(func(st *ipnstate.Status) bool {
		for _, p := range st.Peer {
			if p.PublicKey == atNode.Key && strings.HasPrefix(p.DNSName, "dictate-pc.") {
				return true
			}
		}
		return false
	})
	if _, err := get(); err == nil || !IsPinError(err) || !strings.Contains(err.Error(), "different key") {
		t.Fatalf("server swapped the PC for an attacker: err = %v", err)
	} else {
		t.Logf("swapped key: %v", err)
	}

	// 4. Variant B: the map names the right key for the address, but the
	// WireGuard route for it points to the attacker.
	honestLooking := pcNode.Clone()
	honestLooking.AllowedIPs = nil
	thief := atNode.Clone()
	thief.AllowedIPs = append(append([]netip.Prefix{}, atNode.Addresses...), pcNode.Addresses...)
	control.AddRawMapResponse(phoneKey, &tailcfg.MapResponse{Peers: []*tailcfg.Node{honestLooking, thief}})
	waitMap(func(st *ipnstate.Status) bool {
		for _, p := range st.Peer {
			if p.PublicKey == atNode.Key && p.AllowedIPs != nil && p.AllowedIPs.Len() > len(atNode.Addresses) {
				return true
			}
		}
		return false
	})
	if _, err := get(); err == nil || !IsPinError(err) || !(strings.Contains(err.Error(), "another key") || strings.Contains(err.Error(), "ambiguous route")) {
		t.Fatalf("server routed the PC's address to the attacker: err = %v", err)
	} else {
		t.Logf("hijacked route: %v", err)
	}

	time.Sleep(500 * time.Millisecond)
	if n := stolen.Load(); n != 0 {
		t.Fatalf("the attacker node received %d connections", n)
	}
}

func mustKey(t *testing.T, s string) key.NodePublic {
	t.Helper()
	k, err := ParseNodeKey(s)
	if err != nil {
		t.Fatal(err)
	}
	return k
}
