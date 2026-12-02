package main

import (
	"net/netip"
	"sync"
	"time"
)

// limiter is a token bucket per client network plus one global bucket, all
// in memory only: nothing about a client is written anywhere, and a restart
// forgets everything. A client network is the IPv4 address, or the /64 of an
// IPv6 address (one IPv6 user usually owns a whole /64).
//
// Honest limits: a per-address limit stops one machine hammering the
// service, not a botnet or someone with many addresses; behind carrier-grade
// NAT many honest people share one IPv4 address and can block each other.
// The global bucket caps the damage either way (accounts per hour).
type limiter struct {
	mu       sync.Mutex
	perHour  float64 // tokens per hour per client network
	burst    float64
	global   bucket
	clients  map[netip.Prefix]*bucket
	maxTrack int // bound on tracked networks (memory); beyond it, new networks are refused
	now      func() time.Time
}

type bucket struct {
	tokens float64
	last   time.Time
	rate   float64 // tokens per second
	burst  float64
}

func (b *bucket) take(now time.Time) bool {
	if b.last.IsZero() {
		b.tokens, b.last = b.burst, now
	}
	b.tokens += now.Sub(b.last).Seconds() * b.rate
	if b.tokens > b.burst {
		b.tokens = b.burst
	}
	b.last = now
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

func (b *bucket) full(now time.Time) bool {
	return b.tokens+now.Sub(b.last).Seconds()*b.rate >= b.burst
}

func newLimiter(perHour, burst, globalPerHour, globalBurst float64) *limiter {
	return &limiter{
		perHour: perHour, burst: burst,
		global:   bucket{rate: globalPerHour / 3600, burst: globalBurst},
		clients:  map[netip.Prefix]*bucket{},
		maxTrack: 200000,
		now:      time.Now,
	}
}

func clientNet(ip netip.Addr) netip.Prefix {
	ip = ip.Unmap()
	if ip.Is4() {
		return netip.PrefixFrom(ip, 32)
	}
	p, _ := ip.Prefix(64)
	return p
}

// allow reports whether ip may make one more request. reason is "client"
// or "global" when not.
func (l *limiter) allow(ip netip.Addr) (ok bool, reason string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	now := l.now()
	key := clientNet(ip)
	b := l.clients[key]
	if b == nil {
		if len(l.clients) >= l.maxTrack {
			l.gcLocked(now)
			if len(l.clients) >= l.maxTrack {
				return false, "global"
			}
		}
		b = &bucket{rate: l.perHour / 3600, burst: l.burst}
		l.clients[key] = b
	}
	// Check the client first, so a blocked client does not use up global tokens.
	probe := *b
	if !probe.take(now) {
		*b = probe
		return false, "client"
	}
	if !l.global.take(now) {
		return false, "global"
	}
	*b = probe
	return true, ""
}

// gc forgets networks whose bucket is full again (they look like new).
func (l *limiter) gc() {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.gcLocked(l.now())
}

func (l *limiter) gcLocked(now time.Time) {
	for k, b := range l.clients {
		if b.full(now) {
			delete(l.clients, k)
		}
	}
}

func (l *limiter) tracked() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.clients)
}
