# Dictate server: dictate from your phone, through your own machines

The desktop app does everything on one PC. The server in this folder puts the
same recognizer (and, on a PC with a GPU, the same written-text model) behind
an HTTP API, so a phone or a second computer can dictate through it. The
connection runs over a private WireGuard network (Tailscale with a
self-hosted Headscale control server), so nothing is exposed to the internet
and nothing is decrypted in between.

Two places can do the work, and the phone app will try them in order:

| Where | Latency | Written text (Gemma) | Needs |
|---|---|---|---|
| **Your PC** at home, `python -m server serve` | about 0.1 s per sentence on a desktop CPU | yes, on the GPU | the PC on and in the private network |
| **The VPS** itself | about 1 to 2 s per sentence on 2 vCPUs | no (too slow without a GPU) | 2 GB RAM, 3 to 5 € a month |

The API is the OpenAI transcription API, so the desktop client (provider
"Dictate server"), the phone app and any OpenAI-compatible tool can use it.

## The VPS, from A to Z

You need: a VPS with Ubuntu 24.04/22.04 or Debian 12 (2 GB RAM or more),
root access, and a DNS name that points at it. The name is unavoidable: the
Tailscale apps accept only an HTTPS control server, and a certificate needs
a name. A free one takes a minute at [duckdns.org](https://www.duckdns.org)
(add a domain, enter the server's IP).

```bash
curl -fsSL https://raw.githubusercontent.com/winidi/dictate/main/server/install-server.sh -o install-server.sh
sudo bash install-server.sh
```

The script asks four things (DNS name, your name, an email for certificate
warnings, whether this VPS should transcribe itself) and then installs:

1. firewall (SSH, 80, 443, STUN, WireGuard) and automatic security updates
2. **Headscale** (pinned version) with a Let's Encrypt certificate and the
   built-in relay, which carries traffic when phone and PC cannot reach each
   other directly (mobile carriers' NAT). The relay sees only ciphertext.
3. the Tailscale client on the VPS, so it is a member of the network as `dictate-server`
4. optionally the Dictate server with the Parakeet model as a system service,
   reachable from the private network only
5. the `dictate-server` command

It ends by printing your own join code. Re-running it is safe.

**A server that already runs other things.** Nothing is deleted. Existing
firewall rules stay and only ours are added; the firewall is switched on
only when it was off and nothing else listens for the internet. The Dictate
server listens on the private network address only, so it is never exposed
whatever the firewall does. An existing `/opt/dictate` that is not a Dictate
checkout is left alone (the script stops).

**A web server already on ports 80 and 443.** Then headscale runs behind
it: on `127.0.0.1:8080` without TLS, the web server terminates HTTPS for
`https://<name>`. With nginx the script does that itself (a new site file
`dictate-headscale.conf`, nothing else touched, certificate through
certbot). With Caddy, Apache or a proxy in Docker it prints what to add and
waits. Headscale's log then says `listening without TLS`, which is expected
in that mode. Cloudflare's proxy does not work in front of headscale.

**A server at home** works too, as long as the router forwards ports 80 and
443 (and 3478/udp for the relay) to it; the DNS check only compares the
name with the public address.

### Adding a person or device: one join code

```bash
dictate-server add anna
```

prints a single join code, `dictate://join?control=...&key=...&server=...&token=...`,
and a QR code of it. It carries everything a device needs: the network, a
key to join it (7 days, several devices), the server address and Anna's
token.

- **PC with Dictate, Linux**: `./server/join.sh '<code>'` installs the
  Tailscale client, joins the network, checks that the server accepts the
  token and switches Dictate to the "Dictate server" provider. Add `--serve`
  and the PC becomes a server as well, with its own Parakeet and Gemma for
  the phone (a user systemd service; it prints a second URL and token for
  the phone).
- **PC with Dictate, Windows**: `powershell -ExecutionPolicy Bypass -File server\join.ps1 '<code>'`
  does the same (Tailscale through winget or its MSI).
- **Phone**: install *Tailscale* (Play Store or F-Droid). Settings → Accounts →
  three dots → *Use an alternate server* → `https://<your name>`. Close the
  login page, then Accounts → three dots → *Use an auth key* → the key from
  the code. Then the Dictate app scans the QR code. (Tailscale's app cannot
  read our QR code itself, so these two taps stay manual.)

`dictate-server list`, `remove <name>`, `status`, `logs` and `update` do what
they say.

### Why Headscale and not plain Tailscale?

Plain Tailscale (the company's free plan, up to 3 users) does the same job
with no VPS, no DNS name and no certificate: install the app, log in with a
Google, Microsoft or GitHub account on phone and PC, done. The encryption is
the same; only the list of your devices and their keys lives at Tailscale.
Headscale keeps that on your own server. The Dictate pieces do not care
which one you use: the control server URL is the only difference, and
`python -m server serve` on your PC works with both.

## The server on your PC

```bash
.venv/bin/python -m server token add anna     # a token for Anna's phone
.venv/bin/python -m server serve              # listens on the PC's Tailscale address
```

It reads your own `config.json`: your vocabulary, your written-text settings
and your Gemma model serve the phone too. `--host 0.0.0.0` serves the LAN
without any VPN; `--threads 4,2,2` overrides the recognizer plan.
`python -m server bench` measures what one recognizer costs in RAM, the decode
time per thread count and the throughput of the planned pool;
`python -m server loadtest` measures a running server (below).

### Several people at once

One recognizer instance decodes one recording at a time, and sherpa-onnx
fixes its thread count when it is created. So the server keeps several
instances: the first with up to four threads (the fastest answer when one
person dictates), the others with two (per core they get the most audio
through). Together they fill the physical cores plus half of the SMT threads;
on a VPS that is its vCPUs. Each instance holds its own copy of the model:
about 0.7 GB once loaded, 1.1 to 1.3 GB after decoding (ONNX Runtime keeps the
working memory of the longest piece it has seen, so the server decodes in
pieces of at most 30 s). The plan counts 1.3 GB per instance and 1 GB for the
rest; the RAM caps the count:

| Machine | Plan (threads per instance) |
|---|---|
| 2 vCPU, 4 GB | `[2, 1]` |
| 4 vCPU, 8 GB | `[4, 2]` |
| 8 vCPU, 16 GB | `[4, 2, 2, 2]` |
| 16 cores / 32 threads, 47 GB (this desktop) | `[4]` + 11 × `[2]` |

Only the first instance loads at start (`--preload N` loads more); the others
load in the background when requests start to wait, and a waiting request
takes whichever instance frees up or becomes ready first, in order of
arrival. No further instance is loaded while less than `--min-free-mb`
(1000) would stay free.

All heavy work (reading the upload, decoding, the language model) runs in
worker threads, so `/health` and `/api/*` answer in milliseconds however busy
the recognizers are. The number of requests inside the server is bounded:
the recognizers plus a queue (`--queue`, default 4 per recognizer, at least
8). Beyond that the answer is `503` with a `Retry-After` estimated from the
queue and the recent decode time; the phone app retries once after it. One
token may have two requests inside at once (`--per-token`); a third gets
`429` with a `Retry-After`, so one device cannot crowd out the others. A
request waits at most 30 s for a recognizer.

Written text: in server mode llama-server runs `--polish-slots` (default 4)
slots with continuous batching, each with its own 4096-token context. A
request waits for a slot only as long as the polish timeout (8 s) still
leaves room for the answer; when no slot frees up in time, or the model is
slow or fails, the raw text goes out at once (JSON: `"polished": false,
"polish_skipped": "busy" | "error"`); edit mode (`selection`) answers 503
instead. Inside the desktop app the phone server shares the desktop's
llama-server and lets at most two phone requests at it at once.

Nothing is written to disk; the log holds durations and character counts.

### How many people a machine serves

Measured on this desktop (Ryzen 9 7950X3D, 16 cores / 32 threads, 47 GB,
RTX 5090, Windows 11), `python -m server loadtest`: N clients send a 9.2 s
German sentence at the same moment, twice each.

| at once | before: p50 / p95 / max | before: per s | after: p50 / p95 / max | after: per s | `/health` before → after |
|---|---|---|---|---|---|
| 1 | 0.33 / 0.34 / 0.34 s | 3.0 | 0.33 / 0.34 / 0.34 s | 3.0 | 0.13 s → 0.002 s |
| 4 | 1.12 / 1.70 / 1.92 s | 3.1 | 0.58 / 0.63 / 0.63 s | 6.6 | 1.1 s → 0.003 s |
| 8 | 2.55 / 2.57 / 2.57 s | 3.1 | 0.77 / 0.87 / 0.90 s | 10.0 | 2.0 s → 0.016 s |
| 16 | 4.65 / 5.74 / 6.42 s | 3.1 | 1.19 / 2.18 / 2.21 s | 10.8 | 4.0 s → 0.014 s |
| 32 | 6.46 / 15.1 / 17.1 s | 3.1 | 2.31 / 3.30 / 3.43 s | 11.0 | > 5 s (timeouts) → 0.04 s |

"Before" is the server up to this change (every request decoded on the
event loop, so one recognizer worked and everything else waited, `/health`
included). "After" is the default plan, 12 instances, warm; the server then
holds 10.8 GB (up to ~16 GB once every instance has decoded 30 s pieces).
The first burst after a start is slower while instances load (4 at once:
p50 1.3 s). 64 at once: 60 answered (p95 5.2 s), 4 got 503; with the retry
after `Retry-After` all 64 came through. 27 s recordings: 3.1 per second
(84x real time), 32 at once p95 11.7 s.

With written text (Gemma 4 E2B Q4 on the RTX 5090) the language model runs
beside the recognizers: about +0.15 s per dictation. With 4 recognizers and
4 slots the throughput was the same as without (32 at once: 6.5 per second
with written text, 5.9 without); with 8 recognizers and a single slot 8.0 instead of 9.7 per second
(16 at once p95 2.2 s, 32 at once p95 4.1 s). The model alone handles about 4.3 dictations per
second with one slot, 6 with two, 7 with four (60-word dictations; eight
slots bring nothing more), so on this PC the CPU is the limit, not the GPU.
Before this change a polished dictation took the event loop for decode and
model together: 2.1 per second whatever the load, 32 at once p95 19 s.

**Rule of thumb.** What decides is how many dictations arrive in the same
moment, not how many people there are: a person who dictates a lot speaks
perhaps 15 minutes an hour in 10 to 30 s pieces, an average office user much
less. A machine that gets through X times real time keeps a burst of N
dictations of L seconds under about N × L / X seconds.

| Machine | Throughput (9 s dictations) | 20 at once, last one done after | People |
|---|---|---|---|
| This desktop, 16 cores, Parakeet only (measured) | ~11/s, 100x real time | ~2.5 s | 100 easily (several hundred light users) |
| This desktop with written text on the GPU (measured with 8 recognizers, 1 slot) | ~8/s | ~3 s | 100 easily |
| 8-vCPU VPS, 16 GB, no GPU (*extrapolated*) | ~1.5 to 2.5/s, 15 to 25x | ~8 to 12 s | 25 to 50 |
| 4-vCPU VPS, 8 GB, no GPU (*extrapolated*) | ~1/s, 8 to 12x | ~15 to 25 s | 10 to 25 |

The VPS rows are estimates, not measurements: under full load one thread of
this desktop gets through about 5x real time (two-thread instances); a VPS
vCPU is usually one SMT thread of a slower, shared server core, assumed here
at a third to a half of that, and the plan for 4 and 8 vCPUs is `[4, 2]` and
`[4, 2, 2, 2]`. Written text without a GPU is not worth it on a
VPS: Gemma on 4 to 8 vCPUs takes seconds per dictation and competes with the
recognizers for the same cores; under load it falls back to the raw text
after the timeout.

**On the target machine**, measure instead of trusting the table:

1. `python -m server bench`: RAM of one instance, seconds per decode with
   1/2/4 threads, and the throughput with every planned instance busy.
2. Start the server, create one token per simulated person
   (`python -m server token add user1` ...), then
   `python -m server loadtest --url http://<server>:8000 --token @tokens.txt --levels 1,4,8,16,32 --polish both`,
   with your own recordings as arguments if they are longer.
3. Look at p95 at the burst size you expect (it should stay under 2 to 3 s),
   `health-max` (milliseconds), 503s at that size, and the server's RAM
   (`rss MB`, and the system's free memory after long dictations).
   If RAM runs short, pass fewer instances with `--threads`.

## API

```
POST /v1/audio/transcriptions      Authorization: Bearer dk_...
  multipart: file (WAV any rate; FLAC/OGG/Opus with soundfile), model,
             response_format = text | json | verbose_json, prompt, language
  Dictate extras: polish = 1|0, mode = "Email" | free instructions,
                  app, title (the window the text goes into),
                  store = 1 (keep it in this PC's history: only while store_dictations is
                  "ask" for this token), client = phone | desktop (the history line's source)
  -> text, or {"text", "raw", "polished", "duration", "decode_s"[, "polish_skipped"]}
  every answer: X-Brepper-Store: off | ask (this token's store_dictations)
  503 + Retry-After: the queue is full; 429 + Retry-After: this token has two requests running
GET  /api/privacy                  {"usage_visible": true, "usage_per_person": bool,
                                   "store_dictations": "off"|"ask", "bot_keeps_history": bool},
                                   always the caller's own token
POST /api/privacy                  {"consent": true|false}: the person's answer while "ask"
                                   (ignored while "off"); answers like GET
GET  /api/tokens                   200 {"tokens": [{"name": ...}], "bots": [...]} for a valid token
GET  /api/modes                    {"polish": bool, "modes": [{"name", "instructions"}], "bot": bool,
                                   "bots": [{"id": "bot"|"claude"|"pi", "label"}]}: the pie-menu
                                   modes of this server and whom the phone may ask, for its ring
POST /v1/responses                 the person's bot (relayed), or with "brepper_backend": "claude" | "pi"
POST /v1/chat/completions          Claude Code / Pi on this PC, owner's devices only (403 otherwise,
                                   404 while off, 503 + Retry-After with two runs going);
                                   "brepper_allow": [mcp__…], "brepper_allow_always": bool for
                                   Claude's permission card; brepper_* never reach a bot
GET  /health                       no auth: "pool" (total, ready, loading, busy, queued, avg_decode_s),
                                   "queue" (length, inside, capacity, per_token_limit, rejections),
                                   "polish_slots" (total, busy, waiting, skipped_busy), "rss_mb"
```

## The phone app (next step, own repository)

The Android app lives in its own repository. It will show a floating bubble
beside the keyboard as Wispr Flow does, insert text through an accessibility
service, and talk to this server with the join and setup codes above,
`/v1/audio/transcriptions`, `/api/tokens` and `/api/modes`.
