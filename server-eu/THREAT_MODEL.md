# Threat model: Dictate network, variant 2 (our coordination server)

Scope: a private user's Dictate PC and phone(s) join a Headscale run by us
(Germany), registered anonymously through `dictate-register`. Audio and text
flow phone ⇄ PC only. Variant 1 (a company runs the same stack itself) has the
same model with the company in our place.

## Parts and trust

| Part | Holds | Trusted for |
|---|---|---|
| Dictate PC (desktop + `dictate-net`) | node private key, Dictate tokens, audio/text | everything (it is the user's) |
| Phone (app + embedded node) | node private key, Dictate token, PC's node key (pin) | everything |
| Headscale (our VPS) | node *public* keys, IPs, names, map of who-is-in-which-account, pre-auth keys (hashed? see audit), DERP relay | availability, honest maps (but see pinning) |
| DERP relay (inside Headscale) | relays WireGuard packets it cannot decrypt | availability only |
| dictate-register | Headscale API key, HMAC secret | handing out accounts |

## What our server sees and stores

Stored (SQLite in the `headscale-data` volume):
- per account: a random name (`d-<20 hex>`), creation time. No e-mail, no
  name, no password.
- per device: WireGuard node public key, machine key, disco key, tailnet IPs,
  host name (Dictate sends the generic `dictate-pc`; the phone sends
  `dictate-<model>` today: should become generic too), OS and version, client
  version, last seen time, **the device's endpoints** (public IP:port as seen
  by STUN and LAN addresses, used to set up direct paths), pre-auth key used.
- pre-auth keys (single-use, expire after 1 h / 30 min).

Seen in transit, not stored by us on purpose:
- the IP address a device connects from (control, DERP, STUN). Headscale's
  info logs contain node names/keys and some addresses; set `log.level: warn`
  in production and keep container logs short (`docker` log rotation).
- DERP: which device sends how many encrypted packets to which other device
  of the same account, and when (traffic metadata: timing and size of
  dictations). Content is WireGuard-encrypted end to end; the relay has no
  keys.
- dictate-register: the client IP, only in the in-memory rate limiter, for at
  most until its bucket refills; never written. Nothing per request is logged.

Never seen: audio, text, the Dictate bearer tokens, the PC's node *private*
key, the QR code (it goes from the PC screen to the phone camera).

## A compromised (or malicious) coordination server

Could:
- **Deny service**: drop accounts, stop relaying, break maps.
- **See and change metadata** as above (who is online, when they dictate,
  their IP addresses).
- **Add a device to an account** (it controls registration): the device
  would see the user's PC in its map and could connect to the PC's Dictate
  port. It then still needs a Dictate bearer token: the PC's server rejects
  requests without one (401). Tokens are 256-bit random values that only the
  QR code carries; the server never sees them.
- **Hand the phone a false map** (another key for the PC's name or address,
  or route the PC's address to another device). With key pinning the phone
  refuses before a byte is sent: it checks owner (WhoIs) and route
  (longest-prefix match over all peers' AllowedIPs) against the node key from
  the QR code, before and after connecting, and opens a fresh connection per
  request while pinned. Tested: `node/pin_test.go` (wrong key, address
  handed to an attacker, route hijacked) and the live stack.
- **Race the check**: the map is trusted *at the moment of the check*. A
  server that swaps the route in the window between the check after connect
  and the first write, or in the middle of a long upload, could have packets
  of that one connection encrypted to its own key (the TCP payload, i.e. part
  of a request with token and audio). This needs precise timing and is
  detectable afterwards (the phone logs every map change), but it is not
  excluded. **Closed (prototype, 10 Nov 2026)** by pinning the content too,
  not only the tunnel: `dictate-net --tls-port 8443` terminates TLS 1.3 with
  a self-signed ECDSA P-256 certificate whose fingerprint (`tls=sha256:…`,
  SHA-256 over the public key) is in the QR code next to the node key; the
  phone sends only https to that host, accepts only that key and refuses
  plain http to it (`tlspin/`, `node/tlspins.go`, `forward/`). A swapped
  route now only yields a failed handshake. Codes without `tls` (older
  phones) still use the plain port and keep this gap.
- **Downgrade/plain-http**: the clients accept plain http control only on
  loopback; production is https (Caddy, Let's Encrypt). A compromised server
  holds the TLS key anyway; TLS protects against third parties on the path.

Cannot (with pinning and Dictate's token):
- read audio or text, or impersonate the PC towards the phone, or the phone
  towards the PC's server without a token;
- learn the Dictate tokens or the QR code;
- decrypt relayed traffic.

Not protected against: a compromised PC or phone; a malicious app build; the
phone pairing with a wrong QR code (social engineering).

## Headscale's security posture and our duties

- Headscale is a community project (BSD-3), not Tailscale Inc.'s code, though
  it reuses Tailscale's libraries. 0.29.7 (30 Oct 2026) is a security release
  fixing 12 findings from an automated scanner (DoS class, none critical).
  Expect more: **we must follow releases** (watch GitHub releases / security
  advisories) and update within days for security releases. Pin the image
  tag (`HEADSCALE_VERSION`), test on a staging copy, then roll out; a DB
  backup before every upgrade (`headscale-data` volume, SQLite file).
- Also Tailscale client versions: the minimum client version Headscale
  accepts rises over time; Dictate's embedded tailscale.com must be updated
  with it (now v1.104.5; Headscale 0.29.7 asks for ≥ v1.104.4 for the SSH
  fixes, which Dictate does not use).
- `autogroup:self` is documented by Headscale as "inefficient" (per-node
  filter compilation); see the scale test for what that means in numbers.
- Admin surface: Headscale's REST API is reachable only on the internal
  Docker network (Caddy answers 404 for `/api`, `/swagger`, `/metrics`); the
  API key lives only in `dictate-register` (file, 0600). The policy is in
  file mode, so the API key cannot change the isolation rules.

## VPS hardening (checklist)

- Debian/Ubuntu LTS, unattended-upgrades on, reboot window.
- SSH: keys only, no root login, non-default user, fail2ban or nftables
  rate limit; ideally SSH only from a management address or over a separate
  admin tailnet.
- Firewall (nftables / provider firewall): allow only 22 (restricted), 80,
  443/tcp, 3478/udp. Docker publishes nothing else (loopback bindings).
- Docker: containers read-only, `cap_drop: ALL`, `no-new-privileges`, memory
  limits (as in the compose file); log rotation (`max-size`), no remote
  logging.
- Backups: encrypted (restic/borg) of the two volumes; the HMAC secret and
  the API key are secrets.
- Monitoring without personal data: Headscale's metrics on loopback, scraped
  locally; alert on memory/CPU and certificate expiry.
- Hoster: a German/EU provider with a DPA (AVV) under GDPR; data stays in
  the EU. Privacy policy: list what is stored (see above), retention
  (accounts without devices: 24 h; devices: until "forget" or e.g. 12
  months without being seen — to be implemented in the sweep).

## What needs an independent audit

1. `node/pin.go` and its use in `mobile` (the core claim "the server cannot
   impersonate the PC"), including the TOCTOU window above and whether any
   tsnet code path dials without `DialTailnet`.
2. The embedded node on Android: state directory permissions, what tsnet
   still writes or sends (logs are off: `TS_NO_LOGS_NO_SUPPORT`, logtail off),
   DNS behaviour.
3. `dictate-register`: account secret design (HMAC, no rotation yet), rate
   limiting, the API-key scope (it is a full admin key: Headscale has no
   scoped keys), input handling.
4. Headscale configuration and the policy (autogroup:self) against cross-
   account reachability, including tagged nodes, subnet routes and exit
   nodes (must stay unused/forbidden), and Headscale's own code paths that
   bypass the policy (e.g. DERP `verify_clients` only checks "known node").
5. The Dictate PC server: token handling, that it binds 127.0.0.1 only, and
   that `dictate-net` forwards exactly one port.
6. Operational: VPS hardening, backups, update process, incident response,
   GDPR documentation (records of processing, DPA, privacy policy).
