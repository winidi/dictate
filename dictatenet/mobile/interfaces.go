package mobile

import (
	"errors"
	"net"
	"strconv"
	"strings"

	"tailscale.com/net/netmon"
)

// InterfaceProvider is implemented by the app: Android does not let apps
// read the interface list through netlink (Android 11+), so the node asks
// Java's NetworkInterface instead. One interface per line:
//
//	name index mtu flags | addr/prefix addr/prefix …
//
// flags: comma-separated up, broadcast, loopback, p2p, multicast.
// Example: "wlan0 30 1500 up,broadcast,multicast | 192.168.1.20/24 fe80::1/64"
type InterfaceProvider interface {
	Interfaces() string
}

// ParseInterfaces turns the provider's text into netmon interfaces.
func ParseInterfaces(text string) ([]netmon.Interface, error) {
	var out []netmon.Interface
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		head, tail, _ := strings.Cut(line, "|")
		f := strings.Fields(head)
		if len(f) < 4 {
			return nil, errors.New("interfaces: bad line: " + line)
		}
		idx, err1 := strconv.Atoi(f[1])
		mtu, err2 := strconv.Atoi(f[2])
		if err1 != nil || err2 != nil {
			return nil, errors.New("interfaces: bad numbers: " + line)
		}
		var flags net.Flags
		for _, fl := range strings.Split(f[3], ",") {
			switch fl {
			case "up":
				flags |= net.FlagUp | net.FlagRunning
			case "broadcast":
				flags |= net.FlagBroadcast
			case "loopback":
				flags |= net.FlagLoopback
			case "p2p":
				flags |= net.FlagPointToPoint
			case "multicast":
				flags |= net.FlagMulticast
			}
		}
		var addrs []net.Addr
		for _, a := range strings.Fields(tail) {
			ip, ipnet, err := net.ParseCIDR(a)
			if err != nil {
				continue
			}
			ipnet.IP = ip
			addrs = append(addrs, ipnet)
		}
		ni := &net.Interface{Index: idx, MTU: mtu, Name: f[0], Flags: flags}
		out = append(out, netmon.Interface{Interface: ni, AltAddrs: addrs})
	}
	return out, nil
}

// RegisterInterfaceProvider must be called once before Start on Android.
func RegisterInterfaceProvider(p InterfaceProvider) {
	netmon.RegisterInterfaceGetter(func() ([]netmon.Interface, error) {
		return ParseInterfaces(p.Interfaces())
	})
}

// NetworkChanged tells the node that the default network changed (Wi-Fi to
// mobile data and back). ifName "" means no network. On Android netmon only
// polls every 10 minutes, to save battery, and relies on this call.
func NetworkChanged(ifName string) {
	setDefaultRouteInterface(ifName)
	mu.Lock()
	n := current
	mu.Unlock()
	if n == nil || n.Server() == nil {
		return
	}
	// Only a running node is told: Android reports the current network the
	// moment the callback is registered, and a link change while the node
	// registers makes the control client register a second time, which a
	// single-use key refuses ("authkey used"); the node then stays logged out.
	if n.State() != "Running" {
		return
	}
	defer func() { recover() }() // shutting down
	if m := n.Server().Sys().NetMon.Get(); m != nil {
		m.InjectEvent()
	}
}
