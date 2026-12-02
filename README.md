<div align="center">

<img src="docs/media/logo.png" width="96" alt="Brepper logo">

# Brepper

**Hold a key. Speak. Pick in a circle what happens to your words.**

Offline voice dictation for Windows and Linux that types, writes emails, translates,<br>
or asks your own AI agent about the windows you point at.

[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux-15181e)](#download)
[![Latest release](https://img.shields.io/github/v/release/winidi/brepper?color=1d7f55)](https://github.com/winidi/brepper-dictate/releases/latest)
[![Speech recognition: local](https://img.shields.io/badge/speech-on%20your%20CPU-5b6370)](#private-by-design)

[Download](#download) · [Website](https://brepper.com) · [Guide](docs/guide.md) · [Releases](https://github.com/winidi/brepper-dictate/releases)

<img src="docs/media/circle.gif" width="640" alt="Hold Ctrl, point at Email in the circle, speak, let go: a finished email appears in Gmail">

</div>

---

Brepper is an open-source alternative to cloud dictation apps like Wispr Flow. Your voice is turned into text **on your own computer** by NVIDIA's Parakeet model, with no account and no subscription. A small circle at the mouse pointer decides what the words become, and one of its slices hands your question, together with the windows you double-clicked, to **your own AI agent**: Hermes, Claude Code, Ollama or anything that speaks the OpenAI API.

## Download

| System | File | |
|---|---|---|
| **Windows 10 / 11** | [`Dictate-Setup-<version>.exe`](https://github.com/winidi/brepper-dictate/releases/latest) | Installs for your user, no admin rights |
| **Ubuntu, Debian, Mint** (22.04 / 12 / 21 or newer) | [`dictate_<version>_amd64.deb`](https://github.com/winidi/brepper-dictate/releases/latest) | Best on an X11 session, see [Requirements](#requirements) |
| **Other Linux** | [`Dictate-<version>-x86_64.AppImage`](https://github.com/winidi/brepper-dictate/releases/latest) | `chmod +x` and start it |
| **Android** | [Google Play](https://play.google.com/store/apps/details?id=com.brepper.dictate) | Dictates through your own PC, see [below](#your-phone-dictates-through-your-pc) |
| **macOS** | coming soon | |

The speech model (about 650 MB) downloads on first start; after that Brepper works without a network. The Windows installer is not signed yet, so Windows may say *"Windows protected your PC"*: click *More info → Run anyway*.

## How it works

1. **Hold** `Ctrl` (or any key or mouse button you choose).
2. **Speak.**
3. **Pick**: nudge the mouse, and a circle opens at the pointer. Point at what you want.
4. **Let go.** The text lands where your cursor is: in any app, editor, terminal or browser.

Don't move the mouse, and you get exactly what you said.

## The circle

<img src="docs/media/circle.png" width="420" align="right" alt="The circle with Ask your bot opened: Claude or Local, then the model, then how long it thinks">

| Point at | You get |
|---|---|
| **Centre** | *Verbatim*: exactly what you said |
| **Written text** | What you said, cleaned up: fillers and false starts gone, punctuation fixed, your wording kept |
| **English** | Your words translated into natural English |
| **Email** | A complete email: subject, greeting, body, placeholders like `[Name]` for what you didn't say |
| **Short message** | The message cut to its facts, ready for a chat |
| **Ask your bot** | Your question goes to your agent; the answer opens next to the pointer |
| **Your own** | Up to eight slices, each one line: `Formal = Rewrite this as a formal letter.` |

Everything except *Verbatim* uses a small local language model. Brepper downloads one when you switch it on (Gemma 4 via llama.cpp), or uses the Ollama or LM Studio you already run.

<br clear="right">

Click a slice and the circle folds into a small pill, so you can click through windows and tabs while you keep talking.

## Ask your own agent about what's on screen

<img src="docs/media/agent.gif" width="720" alt="Hold Ctrl, double-click two GitHub pages, ask Claude which is faster on an RTX 5090; the answer appears next to the pointer, then Continue in terminal opens the same conversation in Claude Code">

- **Point at windows**: while you hold the key, **double-click** up to five windows. Their titles, the text you marked and a picture of each go with your question.
- **Bring your agent**: [Hermes](https://github.com/NousResearch/hermes-agent), **Claude Code** and **Pi** on your PC with their own skills and logins, or any OpenAI-compatible server: Ollama, LM Studio, Open WebUI, LiteLLM, n8n.
- **Keep talking**: the answer window takes follow-ups by voice or keyboard. Drafts the agent writes get their own *Copy* and *Insert*.
- **Pick up later**: conversations are kept on your PC. Open one again in Brepper, or press *Continue in terminal* and carry on in Claude Code, pictures included.
- **In a terminal**: dictate straight into Claude Code, and the windows you clicked arrive as attached images.

## Your phone dictates through your PC

The [Android app](https://play.google.com/store/apps/details?id=com.brepper.dictate) sends your voice to **your own PC**, which recognizes it and sends the text back. Your phone carries no model and no cloud account.

Pairing is one QR code. The connection is end-to-end encrypted (WireGuard) and goes directly from phone to PC wherever it can, also over mobile data. The small service that introduces the two devices cannot read what you say. The built-in introduction service is free but comes without any guarantee; for daily or team use, run your own Headscale (a small server is enough, see [server-eu](server-eu/)) or use your own Tailscale network.

## Private by design

- **Speech is recognized on your CPU.** German ([parakeet-primeline](https://huggingface.co/flozen1981/parakeet-primeline-onnx)) or 25 European languages ([Parakeet TDT v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)). Cloud transcription (Groq, OpenAI) is there only if you add a key.
- **Writing help runs locally too**: a small Gemma 4 model via llama.cpp, downloaded only when you switch it on. Or point it at the Ollama or LM Studio you already run.
- **No account, no telemetry.** The log records lengths and timings, never your text.
- **Your agent, your choice**: a question goes to the agent URL you set, and nowhere else.
- **Updates never install themselves.** Brepper tells you a new version exists. You click.

## Requirements

- Windows 10 or 11, or Linux with an **X11 session** (on Ubuntu: *Ubuntu on Xorg* at the login screen)
- **Wayland** works for dictation, but the circle and the window pictures need X11 for now. On GNOME Wayland the shell's own on-screen display names the mode instead of the circle.
- A microphone, about 1 GB of disk space, any recent CPU. A GPU only speeds up the optional writing help.
- On Wayland, Brepper also asks once for permission to read the hotkey (group `input`). Log out and back in after that.

Something not working? The [guide](docs/guide.md) covers every setting, [Wayland](docs/guide.md#wayland-notes), [troubleshooting](docs/guide.md#troubleshooting) and the [recommended Hermes setup](docs/guide.md#recommended-setup-for-hermes).

## Build from source

```bash
git clone https://github.com/winidi/brepper-dictate.git
cd brepper-dictate
./install.sh          # Linux; on Windows: powershell -ExecutionPolicy Bypass -File install.ps1
```

Details, installers and the tests: [docs/guide.md](docs/guide.md#from-source-linux).

## Contributing

Bug reports and ideas are welcome as [issues](https://github.com/winidi/brepper-dictate/issues). Planning a pull request? Open an issue first so we can talk it through.

**Want Brepper for your team, on your own server?** Write to hello@brepper.com.

## Thanks

[NVIDIA Parakeet](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) and [primeline](https://huggingface.co/flozen1981/parakeet-primeline-onnx) (speech models, CC-BY-4.0) ·
[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) ·
[llama.cpp](https://github.com/ggml-org/llama.cpp) and [Gemma 4](https://huggingface.co/collections/google/gemma-4) ·
[Headscale](https://github.com/juanfont/headscale) and [Tailscale](https://github.com/tailscale/tailscale) ·
[Qt / PyQt](https://riverbankcomputing.com/software/pyqt/). Full list: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## License

[GNU AGPLv3](LICENSE) with [additional terms](LICENSE-ADDITIONAL-TERMS): use, study, change and share Brepper freely. A changed version you pass on or run as a service stays open under the same license, keeps the line "Based on Brepper by Dirk Winiecki" in its About screen, and carries a name of its own. "Brepper" is not part of the license.

This repository was called *dictate* until December 2026. Its history up to then was released under the MIT license and stays available under it; everything since is AGPLv3.
