# Dictate network, European stack

A coordination server for Dictate's built-in network that does not depend on
Tailscale Inc.: [Headscale](https://github.com/juanfont/headscale) 0.29.7 with
its embedded DERP relay and STUN (Tailscale's public DERP map removed), plus
`dictate-register`, a small service that hands out anonymous accounts.

- **Variant 2** (private users): we run this on a VPS in Germany; Dictate PCs
  register without an account.
- **Variant 1** (companies): the company runs the same compose file itself;
  it may skip `dictate-register` and create users/keys with the Headscale CLI.

Audio and text never pass through the server in readable form: phone and PC
talk WireGuard end to end (directly, or through the relay, which only sees
ciphertext), the phone pins the PC's node key from the QR code, and Dictate's
bearer token never leaves the QR code. See `THREAT_MODEL.md`.

```
 Dictate PC (dictate-net)  ─┐                ┌─ Headscale :8080  (control, /derp relay)
                            ├── https 443 ── Caddy                      + STUN udp 3478
 Phone (embedded node)     ─┘                └─ dictate-register :8090 (/v1/*)
          ⇅ WireGuard (direct or relayed, end to end)
```

## Files

| File | What |
|---|---|
| `docker-compose.yml` | headscale + dictate-register, one container each, named volumes |
| `docker-compose.vps.yml` | VPS overlay: Caddy (Let's Encrypt) on 443, STUN public |
| `headscale/config.yaml` | embedded DERP on, `derp.urls: []`, no logtail, no update check |
| `headscale/policy.hujson` | isolation: `autogroup:member → autogroup:self` |
| `register/Dockerfile` | `FROM scratch` + the static Go binary (no base image) |
| `caddy/Caddyfile` | TLS, `/v1/*` → register, rest → Headscale, `/api` `/swagger` `/metrics` blocked |
| `bootstrap.sh` | creates the API key only dictate-register holds |
| `scale/run_scale.sh`, `results/` | scale test and its raw output |
| `THREAT_MODEL.md` | what the server sees, what a compromised server can do, audit list |

Source of the Go parts: `D:\dictate-prototyp\dictatenet` (`cmd/dictate-register`,
`cmd/dictate-scale`, key pinning in `node/pin.go`).

## Local test (this PC)

Docker Desktop keeps its disk on C:, so data lives in named volumes
(`dictate-eu_headscale-data`, `dictate-eu_register-data`), not on D:.

```sh
# build the register binary with the local Go (no builder image)
cd ../dictatenet && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
  go build -trimpath -ldflags="-s -w" -o ../server-eu/register/dictate-register ./cmd/dictate-register
cd ../server-eu
docker compose up -d headscale
docker compose exec -T headscale headscale apikeys create --expiration 365d | tail -n1 > secrets/headscale_api_key
docker compose up -d --build dictate-register
curl -X POST http://127.0.0.1:18090/v1/register     # → control_url, account, pc_key, phone_key
```

Everything is bound to 127.0.0.1 and plain http. The phone reaches it with
`adb reverse tcp:18080 tcp:18080` (control + relay over TCP; STUN/UDP does not
cross adb, so the phone relays). Clients accept plain-http control only on
loopback and then also talk plain HTTP to the relay (`TS_DEBUG_USE_DERP_HTTP`,
set by `node.Config.PlainDERP`); production is TLS everywhere.

## Isolation of users

One Headscale user per Dictate user (PC + phones), created by
`dictate-register` as `d-<20 random hex>`. The policy

```json
{ "grants": [ { "src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"] } ] }
```

lets every untagged device reach only devices of the same user. Headscale
0.29.7 supports `autogroup:self` (docs: `ref/policy.md`; it warns the
implementation compiles filters per node and is "inefficient"). Verified on
the live stack (`dictatenet/node/live_test.go`, run with
`DICTATE_EU_REGISTER=http://127.0.0.1:18090 go test ./node -run TestLiveStack -v`):
each node's map contains only its own user's other device; another user's
node gets "no such host" by name and a timeout by IP; the policy is in file
mode so the API key cannot change it.

What other users still learn: nothing about each other's devices, except that
Headscale's MagicDNS names are unique server-wide (a second `dictate-pc`
becomes `dictate-pc-1`), which reveals that some other device of that name
exists. Random per-account host names would remove that.

## Registration without an account

```
PC                                   dictate-register              Headscale API
POST /v1/register  ───────────────►  rate limit (IP, in memory)
                                     create user d-<random>  ────► POST /api/v1/user
                                     2 pre-auth keys         ────► POST /api/v1/preauthkey ×2
                     ◄─────────────  control_url, account, account_secret = HMAC(secret, account),
                                     pc_key (1 h, single use), phone_key (30 min, single use)
PC joins with pc_key; shows QR: control, phone_key, pin (PC node key), server, token
POST /v1/phone-key {account, account_secret} → a fresh phone key (expired / 2nd phone)
POST /v1/forget    {account, account_secret} → all devices and the account deleted
```

No e-mail, no name, no IP stored: the service keeps no per-account state at
all (the account secret is an HMAC over the account name), only the HMAC key
in its volume. A sweep deletes accounts that got no device within 24 h.

Desktop side: `phone_link.PhoneAccess.net_register(url)`,
`refresh_phone_key()`, `net_forget()` (also deletes the server account);
`net_helper.register/new_phone_key/forget_account`. A registered PC uses the
generic node name `dictate-pc`.

### Abuse protection and its limits (honest)

- Token bucket per IPv4 address or IPv6 /64: 3 at once, 4 per hour
  (`REG_RATE_*`); a global bucket: 60 at once, 600 per hour; a cap on
  accounts (`REG_MAX_USERS`, 20 000). Phone keys: 10 at once, 20/h per address.
- In memory only: a restart of the service resets it (tested: 429 → restart →
  201).
- Stops a single machine; does **not** stop someone with many addresses
  (botnet, IPv6 ranges larger than /64, cloud IPs). People behind carrier-grade
  NAT or one office IPv4 share a bucket and can block each other.
- The global cap turns a flood into a denial of registrations for everyone,
  not into an unbounded database; existing users are unaffected.
- An abuser gains: a private tailnet with our relay (bandwidth!). Relay
  bandwidth per node is not limited by Headscale. Next steps if abused:
  proof-of-work on `/v1/register`, Caddy/nftables connection limits, a relay
  bandwidth cap (DERP has no per-client limit in Headscale today), and a
  sweep of accounts not seen for months.

## Deploy on a German VPS

Size: 2 vCPU / 4 GB is enough for about 1000 users (see the scale test).
Examples (check current prices): Hetzner Cloud CX22/CX23 (Nuremberg/
Falkenstein, 2 vCPU, 4 GB, 20 TB traffic) about 4–6 € per month incl. IPv4;
netcup VPS 1000 (2 vCPU, 8 GB) about 6–8 €. Plus a domain (~1 €/month). Both
offer a GDPR data processing agreement.

1. DNS: `A`/`AAAA` record `net.example.eu` → the VPS.
2. VPS: Debian 12/13, unattended-upgrades, SSH keys only, firewall allowing
   only 22 (restricted), 80, 443/tcp and 3478/udp. Install Docker Engine +
   compose plugin.
3. Copy this folder (without `secrets/`, `results/`). Build the register
   binary on your PC (above) and copy it into `register/`.
4. `.env` (from `.env.example`):
   ```
   PUBLIC_URL=https://net.example.eu
   PUBLIC_IPV4=203.0.113.10
   PUBLIC_IPV6=2001:db8::10
   DOMAIN=net.example.eu
   ACME_EMAIL=ops@example.eu
   STUN_BIND=0.0.0.0
   TRUSTED_PROXY=172.16.0.0/12
   HEADSCALE_LOG_LEVEL=warn
   ```
5. Start: `docker compose -f docker-compose.yml -f docker-compose.vps.yml up -d headscale caddy`,
   then `./bootstrap.sh` (API key → `secrets/`, starts dictate-register),
   then `docker compose -f docker-compose.yml -f docker-compose.vps.yml up -d`.
6. Check: `curl https://net.example.eu/health`, `curl -X POST https://net.example.eu/v1/register`,
   `curl -s https://net.example.eu/api/v1/user` must be 404. DERP check:
   `tailscale debug derp 900` from any client in a test account.
7. Dictate PC: built-in network → "register at https://net.example.eu".
8. Operations: watch Headscale releases and update within days for security
   releases (`HEADSCALE_VERSION`, back up the `headscale-data` volume first);
   Docker log rotation; encrypted backups of both volumes; metrics on
   `127.0.0.1:19090`.

Instead of Caddy, Headscale's own ACME works too (`tls_letsencrypt_hostname`,
listen on 443 directly); Caddy is used here because it also routes `/v1/*` to
dictate-register and hides the admin API.

## Scale test (8 Nov 2026, this PC, Headscale limited to 2 CPUs / 3.5 GB)

`scale/run_scale.sh` starts a second compose project (`dictate-eu-scale`) and
loads it with simulated nodes (`dictatenet/cmd/dictate-scale`: tsnet's own
control client, i.e. registration + map long-poll over Noise, plus a DERP
relay connection per node; no WireGuard/netstack, which do not load the
server). Two nodes per user, policy `autogroup:self`. Raw data in `results/`
(two runs; numbers agree within ~10 %). Run 2:

| nodes | users | join p50/p95 | map update p50/max (user's other device sees the new one) | CPU s per new device | CPU s per reconnect (offline+online) | idle CPU | Headscale RSS |
|---|---|---|---|---|---|---|---|
| 100 | 50 | 1.4 / 1.9 s | 1.4 / 1.7 s | 0.08 | – | 0.2 % | 83 MB |
| 500 | 250 | 1.6 / 2.1 s | 1.5 / 1.9 s | 0.32 | 0.08 | 0.9 % | 189 MB |
| 1000 | 500 | 2.3 / 3.1 s | 1.8 / 2.2 s | 0.90 | 0.15 | 2.7 % | 376 MB |
| 2000 | 1000 | 3.8 / 6.3 s | 3.3 / 3.6 s | 3.30 | 0.24 | 4.0 % | 676 MB (910 MB after probes) |

(100-node row from run 1.) Every new device and every reconnect makes
Headscale send map responses to *all* nodes, also those of other users who
never see the device: ~2–3 per other node per event (`headscale_mapresponse_generated_total`
after 2000 joins: 1.0 M "policy", 1.0 M "peers", 8.3 M "patch"). That is the
per-node policy compilation of `autogroup:self` plus Headscale's broadcast of
changes, and it makes the cost per event grow faster than linear (×3.5 per
doubling for new devices).

**Capacity:** a 2 vCPU / 4 GB VPS plausibly serves ~1000 private users
(2000 nodes): memory is far from the limit (<1 GB), idle load is a few %, and
a reconnect costs 0.24 CPU-s, so even 20 phone wake-ups per user per day
(20 000/day, peak maybe 3000/h) need ~20 % of one core. It bends at **new
devices in bursts**: 3.3 CPU-s each at 2000 nodes, so ~36 new devices (~18 sign-ups with PC + phone) per minute
saturate both cores and joins then take 6 s+. Extrapolated, 4000 nodes would
cost ~12 CPU-s per new device and ~0.5 per reconnect: that is where one small
server stops being comfortable. Shared vCPUs of cheap VPS are slower than
this PC's cores, so plan with half the headroom. Scaling out is easy because
users never need to see each other: run several independent Headscale
instances (`net1.…`, `net2.…`), and let `dictate-register` hand each new
account the `control_url` of the least loaded one.

Not covered: real clients also send endpoint updates when their network
changes (phones switching Wi-Fi/mobile) and netcheck reports; each is another
"patch" fan-out like a reconnect. Relay bandwidth was not load-tested.
