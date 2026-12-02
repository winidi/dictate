# Updates: one click in the app

Dictate checks a feed once a day. When a newer version is there, the tray
menu offers "Install update to X"; one click downloads, verifies and
installs it and restarts Dictate. Nobody downloads a file by hand.

## Feed

A feed is a folder (HTTPS or a local `file://` folder) with:

| File | Content |
| --- | --- |
| `latest.json` | `{"version": "0.9.4", "notes": "one line", "files": {"windows": "Dictate-Setup-0.9.4.exe", "deb": "dictate_0.9.4_amd64.deb", "appimage": "Dictate-0.9.4-x86_64.AppImage"}}` — file names relative to the feed folder; a missing key means no build for that system |
| `SHA256SUMS` | `sha256sum` format: `<64 hex>  <file name>` per line, for every file in `latest.json` |
| `SHA256SUMS.sig` | raw 64-byte Ed25519 signature of the exact bytes of `SHA256SUMS` |

`latest.json` itself is not signed: it only says what to fetch. What gets
installed is trusted only through `SHA256SUMS.sig` → `SHA256SUMS` → the
file's hash. Versions compare as dotted numbers with an optional `+devN`
build counter (`0.9.3+dev6` > `0.9.3+dev5` > `0.9.3`, `0.9.4` > `0.9.3+dev9`).

Feeds:

- stable: `https://brepper.com/download/latest.json` (config `update_feed`)
- development: a local folder, e.g. `file:///home/you/brepper/packaging/dist/dev/`,
  filled by `packaging/publish-dev.sh`; set `update_feed` to it.

## Signing key

Ed25519. The public key (32 bytes, base64) is built into `updater.py`
(`PUBLIC_KEY`) and into the Linux helper. The private key never enters the
repository: GitHub secret `UPDATE_SIGNING_KEY` (PEM) for releases, and
`~/.config/brepper/update-signing-key.pem` (mode 600) on the development PC
for the dev feed.

Signing: `openssl pkeyutl -sign -inkey key.pem -rawin -in SHA256SUMS -out SHA256SUMS.sig`.

## Installing per system

| System | How | Password |
| --- | --- | --- |
| Windows | run `Dictate-Setup-X.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART`; the installer is per user, no admin; Dictate quits first and the installer starts it again | none |
| Linux AppImage | write the new file next to `$APPIMAGE`, make it executable, replace atomically, start it | none |
| Linux .deb | `pkexec /opt/dictate/dictate-update <dir>` where `<dir>` holds the .deb, `SHA256SUMS` and `SHA256SUMS.sig`. A polkit rule shipped with the .deb lets the active local user run exactly this helper without a password. The helper, as root, copies the three files into a fresh root-owned directory, verifies the signature with its own copy of the public key (`openssl pkeyutl -verify -pubin -rawin`), checks the hash and that the package is `dictate`, then `apt-get install -y` it | none |

The helper verifies on its own and trusts nothing the app says: whoever can
run it can only install a Dictate package signed with our key.
