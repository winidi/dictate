//go:build android

package mobile

import "tailscale.com/net/netmon"

func setDefaultRouteInterface(ifName string) { netmon.UpdateLastKnownDefaultRouteInterface(ifName) }
