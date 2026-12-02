package node

// Key pinning: the phone knows its PC's WireGuard node public key from the
// QR code (shown on the PC, never sent to the coordination server). Before
// any byte of a request leaves the phone, the node checks that the tailnet
// address it is about to connect to belongs to exactly that key, both by
// owner (the node with that address, what WhoIs reports) and by route (the
// peer whose WireGuard AllowedIPs win the longest-prefix match, i.e. the key
// the packets are actually encrypted to). A coordination server that hands
// out a different key for the PC's name or address, or routes the PC's
// address to another peer, is refused before the connection is opened, and
// checked once more after it is open.
//
// What pinning cannot do: it trusts the network map at the moment of the
// check. A malicious server that swaps the route in the few milliseconds
// between the check and the first write is not caught by this check alone;
// end-to-end TLS with the PC's certificate pinned closes that window
// (tlspins.go, server-eu/THREAT_MODEL.md).

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strings"
	"time"

	"tailscale.com/ipn/ipnstate"
	"tailscale.com/net/tsaddr"
	"tailscale.com/types/key"
)

// peerWait bounds how long a pinned dial waits for the peer to show up in
// the network map after a start.
const peerWait = 4 * time.Second

// PinError: the peer behind an address is not one of the pinned keys.
type PinError struct {
	Addr   netip.Addr
	Want   []string // pinned keys, short form
	Got    string   // the key the network map names for Addr ("" = none)
	Reason string
}

func (e *PinError) Error() string {
	got := e.Got
	if got == "" {
		got = "none"
	}
	return fmt.Sprintf("tailnet: the device at %s is not the paired PC (%s; expected %s, network says %s)",
		e.Addr, e.Reason, strings.Join(e.Want, ","), got)
}

// IsPinError reports whether err (or what it wraps) is a pin mismatch.
func IsPinError(err error) bool {
	var pe *PinError
	return errors.As(err, &pe)
}

// ParseNodeKey accepts "nodekey:<64 hex>" or the bare 64 hex digits.
func ParseNodeKey(s string) (key.NodePublic, error) {
	s = strings.TrimSpace(strings.ToLower(s))
	if !strings.HasPrefix(s, "nodekey:") {
		s = "nodekey:" + s
	}
	var k key.NodePublic
	if err := k.UnmarshalText([]byte(s)); err != nil {
		return key.NodePublic{}, fmt.Errorf("node: not a node key: %w", err)
	}
	if k.IsZero() {
		return key.NodePublic{}, errors.New("node: zero node key")
	}
	return k, nil
}

// ShortKey is "nodekey:" plus the first 8 hex digits, for messages.
func ShortKey(k key.NodePublic) string {
	s := k.String()
	if len(s) > 16 {
		return s[:16]
	}
	return s
}

// SetPinnedPeers restricts every tailnet connection this node makes to
// peers holding one of keys. An empty list switches pinning off.
func (n *Node) SetPinnedPeers(keys []string) error {
	var pins []key.NodePublic
	for _, s := range keys {
		if strings.TrimSpace(s) == "" {
			continue
		}
		k, err := ParseNodeKey(s)
		if err != nil {
			return err
		}
		pins = append(pins, k)
	}
	n.mu.Lock()
	n.pins = pins
	n.mu.Unlock()
	return nil
}

func (n *Node) pinned() []key.NodePublic {
	n.mu.Lock()
	defer n.mu.Unlock()
	return append([]key.NodePublic(nil), n.pins...)
}

// NodeKey is this node's own WireGuard public key ("nodekey:<hex>"), the
// value the other side pins. "" before the node has keys.
func (n *Node) NodeKey(ctx context.Context) string {
	if n.lc == nil {
		return ""
	}
	st, err := n.lc.StatusWithoutPeers(ctx)
	if err != nil || st.Self == nil || st.Self.PublicKey.IsZero() {
		return ""
	}
	return st.Self.PublicKey.String()
}

// resolve turns host into a tailnet address using only the network map
// (no DNS): an IP literal, a MagicDNS name (with or without the trailing
// dot) or a peer's short name.
func resolve(st *ipnstate.Status, host string) (netip.Addr, error) {
	if ip, err := netip.ParseAddr(strings.Trim(host, "[]")); err == nil {
		return ip.Unmap(), nil
	}
	h := strings.TrimSuffix(strings.ToLower(host), ".")
	for _, p := range st.Peer {
		dn := strings.TrimSuffix(strings.ToLower(p.DNSName), ".")
		short, _, _ := strings.Cut(dn, ".")
		if (dn != "" && dn == h) || (short != "" && short == h) {
			for _, ip := range p.TailscaleIPs {
				if ip.Is4() {
					return ip, nil
				}
			}
			if len(p.TailscaleIPs) > 0 {
				return p.TailscaleIPs[0], nil
			}
		}
	}
	return netip.Addr{}, fmt.Errorf("tailnet: %s is not a device in this network", host)
}

// checkPeer verifies, against the current network map, that ip belongs to
// one of pins by owner and by route. It returns the matching key.
func checkPeer(st *ipnstate.Status, ip netip.Addr, pins []key.NodePublic) (key.NodePublic, error) {
	want := make([]string, len(pins))
	for i, k := range pins {
		want[i] = ShortKey(k)
	}
	fail := func(got key.NodePublic, reason string) (key.NodePublic, error) {
		g := ""
		if !got.IsZero() {
			g = ShortKey(got)
		}
		return key.NodePublic{}, &PinError{Addr: ip, Want: want, Got: g, Reason: reason}
	}
	isPinned := func(k key.NodePublic) bool {
		for _, p := range pins {
			if p == k {
				return true
			}
		}
		return false
	}
	if !tsaddr.IsTailscaleIP(ip) {
		return fail(key.NodePublic{}, "not a tailnet address")
	}
	if st.Self != nil {
		for _, a := range st.Self.TailscaleIPs {
			if a == ip {
				return fail(st.Self.PublicKey, "that is this device itself")
			}
		}
	}
	// Owner: the peers that list ip among their addresses.
	var owner key.NodePublic
	owners := 0
	// Route: longest-prefix match over every peer's AllowedIPs, the
	// decision WireGuard makes when it picks the key to encrypt to.
	var route key.NodePublic
	routeBits, routeTie := -1, false
	for _, p := range st.Peer {
		for _, a := range p.TailscaleIPs {
			if a == ip {
				if owners == 0 || p.PublicKey != owner {
					owners++
				}
				owner = p.PublicKey
			}
		}
		pfxs := []netip.Prefix{}
		if p.AllowedIPs != nil {
			pfxs = p.AllowedIPs.AsSlice()
		}
		for _, pf := range pfxs {
			if !pf.Contains(ip) {
				continue
			}
			switch {
			case pf.Bits() > routeBits:
				route, routeBits, routeTie = p.PublicKey, pf.Bits(), false
			case pf.Bits() == routeBits && p.PublicKey != route:
				routeTie = true
			}
		}
	}
	switch {
	case owners == 0:
		return fail(key.NodePublic{}, "no device has this address")
	case owners > 1:
		return fail(owner, "several devices claim this address")
	case !isPinned(owner):
		return fail(owner, "different key")
	case routeBits < 0:
		return fail(owner, "no route to this address")
	case routeTie:
		return fail(route, "ambiguous route")
	case route != owner:
		return fail(route, "traffic for this address would go to another key")
	}
	return owner, nil
}

// VerifyPeer checks ip against the pinned keys now (nil when pinning is off).
func (n *Node) VerifyPeer(ctx context.Context, ip netip.Addr) error {
	pins := n.pinned()
	if len(pins) == 0 {
		return nil
	}
	if n.lc == nil {
		return errors.New("node: not started")
	}
	st, err := n.lc.Status(ctx)
	if err != nil {
		return err
	}
	k, err := checkPeer(st, ip, pins)
	if err != nil {
		return err
	}
	// WhoIs is LocalAPI's own view (the same network map, but its own
	// lookup path): it must agree.
	w, err := n.lc.WhoIs(ctx, ip.String())
	if err != nil || w == nil || w.Node == nil {
		return &PinError{Addr: ip, Want: []string{ShortKey(k)}, Reason: "WhoIs does not know this address"}
	}
	if w.Node.Key != k {
		return &PinError{Addr: ip, Want: []string{ShortKey(k)}, Got: ShortKey(w.Node.Key), Reason: "WhoIs names another key"}
	}
	return nil
}

// dialPinned resolves address in the network map, verifies the peer, dials
// the verified IP (never the name, so the checked address is the one
// used), and verifies again once the connection is open.
func (n *Node) dialPinned(ctx context.Context, network, address string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(address)
	if err != nil {
		return nil, err
	}
	// Right after a (re)start the node is Running before the server has
	// sent the peers: wait a moment for a name or address to appear. A
	// wrong key is final and not retried.
	var ip netip.Addr
	for wait := time.Now().Add(peerWait); ; {
		st, err := n.lc.Status(ctx)
		if err != nil {
			return nil, err
		}
		ip, err = resolve(st, host)
		if err == nil {
			err = n.VerifyPeer(ctx, ip)
		}
		if err == nil {
			break
		}
		var pe *PinError
		missing := !errors.As(err, &pe) || pe.Reason == "no device has this address"
		if !missing || time.Now().After(wait) {
			return nil, err
		}
		select {
		case <-ctx.Done():
			return nil, err
		case <-time.After(100 * time.Millisecond):
		}
	}
	c, err := n.srv.Dial(ctx, network, net.JoinHostPort(ip.String(), port))
	if err != nil {
		return nil, err
	}
	if err := n.VerifyPeer(ctx, ip); err != nil {
		c.Close()
		return nil, err
	}
	return c, nil
}
