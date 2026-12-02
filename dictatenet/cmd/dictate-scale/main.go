// Command dictate-scale loads a Headscale with many lightweight nodes and
// measures how it copes. Each simulated node is the control-plane half of a
// real tsnet node (tailscale.com/control/controlclient, the very code tsnet
// runs): it registers with a pre-auth key, holds the long-poll map stream
// open (Noise over HTTP/2) and, with -derp, also holds a connection to the
// embedded DERP relay, like a real idle node. What it leaves out (WireGuard,
// netstack, STUN, endpoint updates) does not load the coordination server.
//
//	dictate-scale -control http://127.0.0.1:18080 -api-key-file secrets/headscale_api_key \
//	    -steps 100,500,1000,2000 -metrics http://127.0.0.1:19090/metrics -derp
//
// Per step it prints one JSON line: join latency (register → first map),
// map-update latency (a user's new device → its other device sees it),
// fan-out (how many unrelated nodes received a map update meanwhile), and
// Headscale's CPU seconds and resident memory from its metrics endpoint.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"tailscale.com/control/controlclient"
	"tailscale.com/derp/derphttp"
	"tailscale.com/envknob"
	"tailscale.com/health"
	"tailscale.com/hostinfo"
	"tailscale.com/net/netmon"
	"tailscale.com/net/tsdial"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
	"tailscale.com/types/netmap"
	"tailscale.com/types/persist"
	"tailscale.com/util/eventbus"
)

var (
	controlURL = flag.String("control", "http://127.0.0.1:18080", "Headscale URL (control protocol and API)")
	apiKeyFile = flag.String("api-key-file", "", "Headscale API key file")
	stepsFlag  = flag.String("steps", "100,500,1000,2000", "total node counts to measure at")
	perUser    = flag.Int("per-user", 2, "nodes per user (PC + phone)")
	parallel   = flag.Int("parallel", 16, "registrations in flight")
	probes     = flag.Int("probes", 15, "map-update latency probes per step")
	settle     = flag.Duration("settle", 20*time.Second, "idle time per step before measuring")
	metricsURL = flag.String("metrics", "http://127.0.0.1:19090/metrics", "Headscale metrics endpoint")
	withDERP   = flag.Bool("derp", true, "each node also holds a DERP relay connection")
	derpHost   = flag.String("derp-host", "127.0.0.1", "DERP host")
	derpPort   = flag.Int("derp-port", 18080, "DERP port (plain HTTP)")
	prefix     = flag.String("prefix", "scale-", "user name prefix (cleanup deletes these)")
	cleanup    = flag.Bool("cleanup", true, "delete the scale users and nodes at the end")
	maxClient  = flag.Int("max-client-mb", 6000, "stop if this process uses more than this much heap")
)

type api struct {
	base, key string
	hc        *http.Client
}

func (a *api) do(method, path string, in, out any) error {
	var body io.Reader
	if in != nil {
		b, _ := json.Marshal(in)
		body = bytes.NewReader(b)
	}
	req, _ := http.NewRequest(method, a.base+path, body)
	req.Header.Set("Authorization", "Bearer "+a.key)
	req.Header.Set("Content-Type", "application/json")
	resp, err := a.hc.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	if resp.StatusCode/100 != 2 {
		return fmt.Errorf("%s %s: %d %s", method, path, resp.StatusCode, b)
	}
	if out != nil {
		return json.Unmarshal(b, out)
	}
	return nil
}

func (a *api) newUserKey(name string) (string, error) {
	var u struct {
		User struct {
			ID string `json:"id"`
		} `json:"user"`
	}
	if err := a.do("POST", "/api/v1/user", map[string]string{"name": name}, &u); err != nil {
		return "", err
	}
	var k struct {
		PreAuthKey struct {
			Key string `json:"key"`
		} `json:"preAuthKey"`
	}
	err := a.do("POST", "/api/v1/preauthkey", map[string]any{"user": u.User.ID, "reusable": true, "ephemeral": true,
		"expiration": time.Now().Add(6 * time.Hour).UTC().Format(time.RFC3339)}, &k)
	return k.PreAuthKey.Key, err
}

// simNode is one simulated device.
type simNode struct {
	user       int
	name       string
	nodeKey    key.NodePrivate
	machineKey key.MachinePrivate
	direct     *controlclient.Direct
	derp       *derphttp.Client
	cancel     context.CancelFunc

	mu       sync.Mutex
	peers    int
	maps     int
	firstMap time.Time
	onMap    func(n *simNode, peers int)
}

func (n *simNode) UpdateFullNetmap(nm *netmap.NetworkMap) {
	n.mu.Lock()
	n.peers = len(nm.Peers)
	n.maps++
	if n.firstMap.IsZero() {
		n.firstMap = time.Now()
	}
	cb, peers := n.onMap, n.peers
	n.mu.Unlock()
	if cb != nil {
		cb(n, peers)
	}
	totalMaps.Add(1)
	if pu := probeUser.Load(); pu >= 0 && int64(n.user) != pu {
		otherMaps.Add(1)
	}
}

var (
	otherMaps atomic.Int64 // maps received by nodes of other users during a probe
	probeUser atomic.Int64
	totalMaps atomic.Int64
	bus       = eventbus.New()
	netMon    = netmon.NewStatic()
	tracker   = health.NewTracker(bus)
)

func derpRegion() *tailcfg.DERPRegion {
	return &tailcfg.DERPRegion{RegionID: 900, RegionCode: "dictate-eu", Nodes: []*tailcfg.DERPNode{{
		Name: "900", RegionID: 900, HostName: *derpHost, IPv4: *derpHost, DERPPort: *derpPort}}}
}

// start registers the node and opens its map stream (and DERP connection).
// It returns the time from the start of registration to the first map.
func start(ctx context.Context, user int, name, authKey string) (*simNode, time.Duration, error) {
	n := &simNode{user: user, name: name, nodeKey: key.NewNode(), machineKey: key.NewMachine()}
	return connect(ctx, n, authKey)
}

// connect brings n online: with authKey a first registration, without one
// a known device coming back (a phone whose app starts its node again).
func connect(ctx context.Context, n *simNode, authKey string) (*simNode, time.Duration, error) {
	name, mk := n.name, n.machineKey
	n.mu.Lock()
	n.firstMap = time.Time{}
	n.mu.Unlock()
	dialer := tsdial.NewDialer(netMon)
	dialer.SetBus(bus)
	hi := hostinfo.New()
	hi.Hostname = name
	hi.BackendLogID = key.NewNode().Public().UntypedHexString() // any unique ID; logs go nowhere
	hi.NetInfo = &tailcfg.NetInfo{PreferredDERP: 900}
	d, err := controlclient.NewDirect(controlclient.Options{
		Persist:              persist.Persist{PrivateNodeKey: n.nodeKey},
		GetMachinePrivateKey: func() (key.MachinePrivate, error) { return mk, nil },
		ServerURL:            *controlURL,
		AuthKey:              authKey,
		Hostinfo:             hi,
		DiscoPublicKey:       key.NewDisco().Public(),
		Logf:                 logger.Discard,
		Dialer:               dialer,
		Bus:                  bus,
		HealthTracker:        tracker,
	})
	if err != nil {
		return nil, 0, err
	}
	n.direct = d
	t0 := time.Now()
	lctx, lcancel := context.WithTimeout(ctx, 60*time.Second)
	url, err := d.TryLogin(lctx, controlclient.LoginDefault)
	lcancel()
	if err != nil || url != "" {
		d.Close()
		return nil, 0, fmt.Errorf("login %s: %v %s", name, err, url)
	}
	pctx, cancel := context.WithCancel(ctx)
	n.cancel = cancel
	got := make(chan struct{})
	var once sync.Once
	n.onMap = func(*simNode, int) { once.Do(func() { close(got) }) }
	go func() {
		for pctx.Err() == nil {
			if err := d.PollNetMap(pctx, n); err != nil && pctx.Err() == nil {
				time.Sleep(time.Second)
			}
		}
	}()
	select {
	case <-got:
	case <-time.After(60 * time.Second):
		return n, 0, fmt.Errorf("no map for %s", name)
	}
	n.mu.Lock()
	n.onMap = nil
	dt := n.firstMap.Sub(t0)
	n.mu.Unlock()
	if *withDERP {
		c := derphttp.NewRegionClient(n.nodeKey, logger.Discard, netMon, derpRegion)
		if err := c.Connect(pctx); err == nil {
			n.derp = c
			go func() {
				for pctx.Err() == nil {
					if _, err := c.Recv(); err != nil {
						if pctx.Err() != nil {
							return
						}
						time.Sleep(time.Second)
					}
				}
			}()
		} else {
			derpFail.Add(1)
		}
	}
	return n, dt, nil
}

var derpFail atomic.Int64

func (n *simNode) stop() {
	if n.cancel != nil {
		n.cancel()
	}
	if n.derp != nil {
		n.derp.Close()
	}
	n.direct.Close()
}

type metrics struct {
	CPUSeconds float64
	RSSBytes   float64
	HeapBytes  float64
	Goroutines float64
}

func scrape() (metrics, error) {
	var m metrics
	resp, err := http.Get(*metricsURL)
	if err != nil {
		return m, err
	}
	defer resp.Body.Close()
	sc := bufio.NewScanner(resp.Body)
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	for sc.Scan() {
		f := strings.Fields(sc.Text())
		if len(f) != 2 {
			continue
		}
		v, err := strconv.ParseFloat(f[1], 64)
		if err != nil {
			continue
		}
		switch f[0] {
		case "process_cpu_seconds_total":
			m.CPUSeconds = v
		case "process_resident_memory_bytes":
			m.RSSBytes = v
		case "go_memstats_heap_inuse_bytes":
			m.HeapBytes = v
		case "go_goroutines":
			m.Goroutines = v
		}
	}
	return m, sc.Err()
}

func pct(d []time.Duration, p float64) float64 {
	if len(d) == 0 {
		return math.NaN()
	}
	s := append([]time.Duration(nil), d...)
	sort.Slice(s, func(i, j int) bool { return s[i] < s[j] })
	i := int(math.Ceil(p*float64(len(s)))) - 1
	if i < 0 {
		i = 0
	}
	return float64(s[i].Microseconds()) / 1000
}

func clientMB() float64 {
	var ms runtime.MemStats
	runtime.ReadMemStats(&ms)
	return float64(ms.Sys) / (1 << 20)
}

func main() {
	flag.Parse()
	probeUser.Store(-1)
	envknob.Setenv("TS_DEBUG_USE_DERP_HTTP", "true")
	envknob.SetNoLogsNoSupport()
	log.SetFlags(log.Ltime)
	kb, err := os.ReadFile(*apiKeyFile)
	if err != nil {
		log.Fatal(err)
	}
	a := &api{base: strings.TrimRight(*controlURL, "/"), key: strings.TrimSpace(string(kb)), hc: &http.Client{Timeout: 30 * time.Second}}
	ctx := context.Background()
	var steps []int
	for _, s := range strings.Split(*stepsFlag, ",") {
		v, _ := strconv.Atoi(strings.TrimSpace(s))
		steps = append(steps, v)
	}
	enc := json.NewEncoder(os.Stdout)
	var (
		nodes   []*simNode
		userKey []string
		mu      sync.Mutex
	)
	defer func() {
		for _, n := range nodes {
			n.stop()
		}
		if *cleanup {
			doCleanup(a)
		}
	}()
	before, _ := scrape()
	enc.Encode(map[string]any{"event": "baseline", "hs_rss_mb": before.RSSBytes / 1e6, "hs_heap_mb": before.HeapBytes / 1e6})

	for _, target := range steps {
		// Ramp up to target nodes.
		m0, _ := scrape()
		t0 := time.Now()
		var joins []time.Duration
		var failed atomic.Int64
		sem := make(chan struct{}, *parallel)
		var wg sync.WaitGroup
		for i := len(nodes); i < target; i++ {
			u := i / *perUser
			for len(userKey) <= u {
				k, err := a.newUserKey(fmt.Sprintf("%s%05d", *prefix, len(userKey)))
				if err != nil {
					log.Fatalf("user: %v", err)
				}
				userKey = append(userKey, k)
			}
			sem <- struct{}{}
			wg.Add(1)
			go func(i, u int, k string) {
				defer func() { <-sem; wg.Done() }()
				n, dt, err := start(ctx, u, fmt.Sprintf("sim-%05d", i), k)
				if err != nil {
					failed.Add(1)
					log.Printf("node %d: %v", i, err)
					if n != nil {
						n.stop()
					}
					return
				}
				mu.Lock()
				nodes = append(nodes, n)
				joins = append(joins, dt)
				mu.Unlock()
			}(i, u, userKey[u])
			if clientMB() > float64(*maxClient) {
				log.Printf("client memory limit reached (%.0f MB), stopping", clientMB())
				break
			}
		}
		wg.Wait()
		ramp := time.Since(t0)
		m1, _ := scrape()

		// Idle: what holding the nodes costs.
		mapsBefore := totalMaps.Load()
		time.Sleep(*settle)
		m2, _ := scrape()
		idleMaps := totalMaps.Load() - mapsBefore

		// Map-update latency: a new device for an existing user; how long
		// until the user's other device has it in its map, and how many
		// map updates went to everybody else meanwhile.
		var lat, joinLat []time.Duration
		var fanout []int64
		for p := 0; p < *probes && len(nodes) > 0; p++ {
			mu.Lock()
			watch := nodes[(p*7919)%len(nodes)]
			mu.Unlock()
			watch.mu.Lock()
			base := watch.peers
			seen := make(chan time.Time, 1)
			watch.onMap = func(n *simNode, peers int) {
				if peers > base {
					select {
					case seen <- time.Now():
					default:
					}
				}
			}
			watch.mu.Unlock()
			otherMaps.Store(0)
			probeUser.Store(int64(watch.user))
			tp := time.Now()
			pn, dt, err := start(ctx, watch.user, fmt.Sprintf("probe-%d-%d", target, p), userKey[watch.user])
			if err != nil {
				log.Printf("probe: %v", err)
				continue
			}
			select {
			case ts := <-seen:
				lat = append(lat, ts.Sub(tp))
			case <-time.After(30 * time.Second):
				log.Printf("probe %d: the other device never saw it", p)
			}
			joinLat = append(joinLat, dt)
			time.Sleep(300 * time.Millisecond)
			// map updates received by devices of all other users
			probeUser.Store(-1)
			fanout = append(fanout, otherMaps.Load())
			watch.mu.Lock()
			watch.onMap = nil
			watch.mu.Unlock()
			pn.stop()
			// the probe node is ephemeral; delete it now so the counts stay true
			time.Sleep(200 * time.Millisecond)
		}
		m3, _ := scrape()

		// Reconnect probes: an existing device goes offline and comes back
		// with its saved identity (what a phone does every time the app
		// stops and starts its node). Fan-out of both events to other users.
		var recon []time.Duration
		var offFan, onFan []int64
		var reconCPU float64
		for p := 0; p < *probes && len(nodes) > 1; p++ {
			mu.Lock()
			w := nodes[(p*104729+13)%len(nodes)]
			mu.Unlock()
			c0, _ := scrape()
			otherMaps.Store(0)
			probeUser.Store(int64(w.user))
			w.stop()
			time.Sleep(1500 * time.Millisecond)
			offFan = append(offFan, otherMaps.Load())
			otherMaps.Store(0)
			_, dt, err := connect(ctx, w, "")
			if err != nil {
				log.Printf("reconnect: %v", err)
				probeUser.Store(-1)
				continue
			}
			time.Sleep(1500 * time.Millisecond)
			onFan = append(onFan, otherMaps.Load())
			probeUser.Store(-1)
			recon = append(recon, dt)
			c1, _ := scrape()
			reconCPU += c1.CPUSeconds - c0.CPUSeconds
		}
		med := func(v []int64) int64 {
			if len(v) == 0 {
				return -1
			}
			sort.Slice(v, func(i, j int) bool { return v[i] < v[j] })
			return v[len(v)/2]
		}
		m4, _ := scrape()
		sort.Slice(fanout, func(i, j int) bool { return fanout[i] < fanout[j] })
		var fanMed int64 = -1
		if len(fanout) > 0 {
			fanMed = fanout[len(fanout)/2]
		}
		mu.Lock()
		count := len(nodes)
		mu.Unlock()
		enc.Encode(map[string]any{
			"event": "step", "nodes": count, "users": len(userKey), "failed": failed.Load(), "derp_fail": derpFail.Load(),
			"ramp_s":      ramp.Seconds(),
			"join_ms_p50": pct(joins, 0.5), "join_ms_p95": pct(joins, 0.95), "join_ms_max": pct(joins, 1),
			"ramp_cpu_s":    m1.CPUSeconds - m0.CPUSeconds,
			"idle_cpu_pct":  100 * (m2.CPUSeconds - m1.CPUSeconds) / settle.Seconds(),
			"idle_maps":     idleMaps,
			"update_ms_p50": pct(lat, 0.5), "update_ms_p95": pct(lat, 0.95), "update_ms_max": pct(lat, 1),
			"probe_join_ms_p50": pct(joinLat, 0.5), "probe_join_ms_max": pct(joinLat, 1),
			"fanout_maps_median": fanMed,
			"probe_cpu_s_each":   (m3.CPUSeconds - m2.CPUSeconds) / float64(max(1, len(lat))),
			"hs_rss_mb":          m3.RSSBytes / 1e6, "hs_heap_mb": m3.HeapBytes / 1e6, "hs_goroutines": m3.Goroutines,
			"client_mb":        clientMB(),
			"reconnect_ms_p50": pct(recon, 0.5), "reconnect_ms_max": pct(recon, 1),
			"offline_fanout_median": med(offFan), "online_fanout_median": med(onFan),
			"cpu_s_per_offline_online_cycle": reconCPU / float64(max(1, len(recon))),
			"hs_rss_mb_end":                  m4.RSSBytes / 1e6,
		})
		if count < target {
			log.Printf("stopped below target (%d of %d)", count, target)
			break
		}
	}
}

func doCleanup(a *api) {
	var nl struct {
		Nodes []struct {
			ID   string `json:"id"`
			User struct {
				Name string `json:"name"`
			} `json:"user"`
		} `json:"nodes"`
	}
	if err := a.do("GET", "/api/v1/node", nil, &nl); err == nil {
		for _, n := range nl.Nodes {
			if strings.HasPrefix(n.User.Name, *prefix) {
				a.do("DELETE", "/api/v1/node/"+n.ID, nil, nil)
			}
		}
	}
	var ul struct {
		Users []struct {
			ID   string `json:"id"`
			Name string `json:"name"`
		} `json:"users"`
	}
	if err := a.do("GET", "/api/v1/user", nil, &ul); err == nil {
		for _, u := range ul.Users {
			if strings.HasPrefix(u.Name, *prefix) {
				a.do("DELETE", "/api/v1/user/"+u.ID, nil, nil)
			}
		}
	}
	log.Printf("cleanup done")
}
