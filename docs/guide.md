# Brepper Dictate: the full guide

Everything about installing, setting up and troubleshooting Brepper Dictate.
For the short version, see the [README](../README.md).

## Features

- Push-to-talk or tap-to-toggle modes
- System tray icon with status (ready / recording / transcribing). Closing the window hides it into the tray (a notice says so the first time); Quit is in the tray menu. Without a tray icon closing quits. Starting it again while it runs brings the window back.
- Hotkey bound to any function key, modifier (Ctrl / Alt / Shift), Caps Lock (its own function switched off while Dictate runs), the Copilot key, or a Logitech-style mouse side button
- Text arrives as a **paste** (one key press, the clipboard is restored afterwards) or as **typed keys**, switchable in the main window
- **Vocabulary**: names and terms the recognizer spells by sound, sent to the cloud models as a prompt; `Wrong -> Right` lines are replaced in every transcript, also offline
- Four transcription backends:
  - **Dictate server** (own PC or VPS) — sends the clip to a [Dictate server](../server/README.md) over the LAN or a Tailscale/Headscale network (`/v1/audio/transcriptions`, token from `dictate-server add`). One Parakeet for every device, and the phone app dictates through the same server; this machine carries no model. A Yorik install speaks the same API and works here too.
  - **Groq** cloud — `whisper-large-v3-turbo`, `whisper-large-v3`
  - **OpenAI** cloud — `gpt-4o-mini-transcribe`, `gpt-4o-transcribe`, `whisper-1`
  - **Local** offline — `parakeet-primeline` (German fine-tune of `nvidia/parakeet-tdt-0.6b-v3`, int8 ONNX via [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)). CPU-only, ~50 ms decode for 2 s audio at 4 threads. No network, no API key.
- Optional minimum-hold threshold to ignore accidental modifier presses
- **Optional "written text" pass** — a local Gemma 4 model (via llama.cpp) turns the spoken transcript into written text: filler words and false starts go, punctuation and spelling get fixed, your wording and tone stay. It can match your own writing style and adapt to the window the text goes into. Off by default, runtime and model are downloaded on demand, nothing leaves the machine
- API keys stored locally in `~/.config/dictate/config.json` (mode 600) — `%APPDATA%\Dictate\config.json` on Windows
- **Wayland-compatible**: uses `evdev` for key capture and `wtype` (KDE, wlroots) or `ydotool` (GNOME) for typing, falls back to `pynput`/`xdotool` on X11
- **Windows**: same features, same four backends. Hotkeys come from a low-level keyboard hook plus a mouse hook (`pynput`), text arrives as a paste (the clipboard is restored afterwards and the dictation stays out of the clipboard history), in terminals as `SendInput` Unicode keystrokes, so umlauts and ß arrive intact on any layout. Notifications come from the tray icon, `install.ps1` puts Dictate in the Start Menu. macOS runs on the same code path but is untested.

## Requirements

- Linux (X11 or Wayland — see the Wayland section below; Debian/Ubuntu or Arch family) or Windows 10/11. macOS runs the same code path but is untested. WSL is not supported: it has no microphone and no desktop to type into
- Python 3.10+ only for the script install (the installers below bring everything; on Windows the setup kit in `windows-setup/` brings its own copy too)
- A microphone that PipeWire/PulseAudio (Linux) or Windows can see
- Either a Groq API key (free tier at [console.groq.com](https://console.groq.com)), an OpenAI API key — or nothing at all: the Local provider needs no key and no network

## Install

### Download and double-click (recommended)

Take the file for your system from the [Releases](https://github.com/winidi/brepper-dictate/releases) page. Python is not needed, nothing else has to be installed first:

- **Windows 10/11:** `Dictate-Setup-<version>.exe`. Double-click, choose autostart and a desktop icon if you like, done. No admin rights: Dictate goes to `%LOCALAPPDATA%\Programs\Dictate` for your user only, with a Start Menu entry and an uninstaller (*Settings → Apps*). The installer is not signed yet, so Windows may say *"Windows protected your PC"*: click *More info → Run anyway*. Settings and models stay in the same folders as with `install.ps1`, so a script install keeps everything; the installer replaces its Start Menu (and Startup) shortcut, and the old folder can be deleted afterwards.
- **Ubuntu, Debian, Linux Mint (22.04 / 12 / 21 or newer):** `dictate_<version>_amd64.deb`. Double-click to open it in the software installer, or `sudo apt install ./dictate_<version>_amd64.deb`. It pulls in PortAudio and the typing tools (`xdotool`, `xclip`, `wtype`, `ydotool`). On Wayland the first start asks once for permission to read the hotkey (group `input`, your password); log out and back in afterwards.
- **Other Linux distributions:** `Dictate-<version>-x86_64.AppImage`. Make it executable (`chmod +x`) and start it. Install `xdotool`/`xclip` (X11) or `wtype`/`ydotool` (Wayland) from your distribution for typing.
- **macOS:** `Dictate-<version>.dmg` (Apple Silicon). Untested so far.

The speech model (about 640 MB) is downloaded on first use, as described under *First run*. `Dictate --selftest` (Windows: `"%LOCALAPPDATA%\Programs\Dictate\Dictate.exe" --selftest`, Linux: `dictate --selftest`) checks an install without a microphone: it reads a bundled test sentence and prints what it understood.

To build the installers yourself: `packaging/windows/build.ps1` (PyInstaller + Inno Setup), `packaging/linux/build-deb.sh` (in an `ubuntu:22.04` container, also builds the AppImage), `packaging/macos/build-macos.sh`; the workflow in `.github/workflows/release.yml` does all three for a `v*` tag and attaches them to the release.

### From source: Linux

```bash
git clone https://github.com/winidi/brepper-dictate.git
cd brepper-dictate
./install.sh
```

The installer detects apt or pacman (`--distro=debian|arch` overrides) and adds:

- system packages: `xdotool`, `wtype`, `ydotool`, `xclip`, `libnotify-bin`, `libxcb-cursor0`, `libportaudio2`, `build-essential`, `curl` (the pacman names on Arch); `ydotool.service` is enabled where the unit exists (ydotool 1.x needs its daemon)
- [uv](https://docs.astral.sh/uv/), fetched into `~/.local/bin` if it is not there yet (no shell profile is touched), and with it a self-contained **Python 3.12** plus the packages from `requirements.txt` (`PyQt6`, `sounddevice`, `pynput`, `requests`, `numpy`, `sherpa-onnx`, `soundfile`, `huggingface_hub`, `evdev`) in `.venv` next to the scripts. Dictate therefore runs the same interpreter on every machine, whatever Python the distro ships, and nothing is installed into the system Python. `evdev` has no wheel and is compiled on the spot, hence the compiler. A `.venv` from an older `install.sh` is rebuilt
- membership in group `input` (needed for evdev on Wayland)
- a desktop entry so **Dictate** shows up in your app menu; it starts `.venv/bin/python gui.py`

The Parakeet ONNX model itself (~640 MB) is *not* downloaded by `install.sh` — the download is triggered on demand from Settings when you first pick the local backend, so users who only want cloud transcription don't pay the disk cost.

If the installer added you to the `input` group you must log out and back in for it to take effect (or reboot — see WAYLAND_NOTES.md for the `systemd-linger` gotcha that can defeat a plain logout).

### From source: Windows

Install Python 3.10+ from [python.org](https://www.python.org/downloads/windows/) (tick *Add python.exe to PATH*), then in PowerShell:

```powershell
git clone https://github.com/winidi/brepper-dictate.git
cd brepper-dictate
powershell -ExecutionPolicy Bypass -File install.ps1
```

The installer creates a virtual environment in `.venv` next to the scripts, installs the same Python packages as on Linux (`PyQt6`, `sounddevice`, `pynput`, `requests`, `numpy`, `sherpa-onnx`, `huggingface_hub`), and puts a **Dictate** shortcut in the Start Menu that runs `gui.py` through `pythonw.exe`, so there is no console window. Add `-Autostart` to also start Dictate with Windows. No system packages, no admin rights.

Windows must allow desktop apps to use the microphone: *Settings → Privacy & security → Microphone*.

## First run

Launch **Dictate** from the app menu (or `.venv/bin/python gui.py`). On first launch Settings open with the offline **Local** provider preselected: click *Download model* (one-time, about 640 MB) and you can dictate without a key or a network. Groq, OpenAI and the Dictate server are listed as *Optional* and take an API key or token instead. An existing configuration keeps its provider.

Once the first dictation works, the last step of the welcome offers **Set up agent and circle now**: your agent (Brepper lists Claude Code, Pi and the chat servers it finds running on this computer, such as Hermes, Ollama or LM Studio; one click on *Use it* fills the connection, and a missing Claude Code comes with its install command), written text, and your circle. The same steps run again any time from the tray menu: **Set up agent and circle…**.

**The circle** has 4, 6 or 8 places (Settings → Circle → *Places*). Drag entries onto them; the centre is always *Verbatim*. Click an entry to see what it does. **+ Own entry** makes one of your own: a name, instructions ("Rewrite this as a formal letter", "Put this on my to-do list") and where the words go: the written-text model, one of your agents (your bot, Claude Code, Pi), or *Choose on the circle*, which opens the same arcs as "Ask your bot". An entry for an agent shows its answer in the answer window (Insert, follow-ups) unless you set *Typed straight in where the cursor is*. The circle shows on every dictation, also with nothing set up besides speech recognition (then only its centre, with a red dot while it records).

## Usage

Default hotkey is **Ctrl** (either one). Hold it, speak, release; pressing another key with it (a shortcut like Ctrl+C) cancels. The transcription is typed at the cursor.

In **Settings** you can change:

- **Language** — the interface in English or German (*Deutsch*); the default follows the system language. Switching applies at once
- **Provider** — Local (Parakeet DE, the default), or optionally Groq, OpenAI, a Dictate server
- **Mode** — push-to-talk (hold) or toggle (tap to start / tap to stop)
- **Hotkey** — F1–F12, modifier keys (Ctrl / Alt / Shift / Super), Caps Lock, the Microsoft **Copilot** key, or one of the Logitech-style mouse side buttons (`MOUSE BACK`, `MOUSE FORWARD`, `MOUSE SIDE`, `MOUSE EXTRA`, `MOUSE TASK`). On Linux the Copilot key and the mouse buttons need the evdev backend (i.e. `input`-group setup complete). On Windows the two thumb buttons arrive as `MOUSE BACK` / `MOUSE FORWARD` (`MOUSE SIDE` / `MOUSE EXTRA` are the same two buttons under their Linux names); `MOUSE TASK` and `COPILOT` are Linux-only. Avoid the Super / Windows key on Windows: releasing it opens the Start menu.
  - **Caps Lock**: Dictate only listens to the key, so the desktop would still toggle Caps Lock on every press and the text would come out in capitals. With *Disable the Caps Lock function* (shown below the hotkey, ticked by default) Dictate adds the GNOME keyboard option `caps:none` while it runs and removes it again on quit; other keyboard options are untouched, and a `caps:none` you set yourself stays. Needs GNOME (`gsettings`) and the evdev backend; under the pynput fallback Caps Lock keeps working and Dictate says so. Other desktops: `setxkbmap -option caps:none` by hand
  - **Copilot**: two firmware flavours are handled. Standards-compliant keyboards send `KEY_ASSISTANT` (kernel 6.6 or newer); HP laptops send the shortcut Super+Shift+F23, which Dictate folds into a single Copilot press, and the Super and Shift presses do not cancel the recording. `sudo evtest` shows which one your keyboard sends
- **Insert text by** (main window) — **Paste** puts the text on the clipboard, presses the paste shortcut of the focused window (Ctrl+Shift+V in terminals, Shift+Insert in xterm, Ctrl+V elsewhere; on Windows terminals get keystrokes instead) and restores the previous clipboard text half a second later. One key press instead of one per character, so a long dictation arrives at once, also in a slow terminal. **Type keys** sends one key press per character and leaves the clipboard alone. Pasting works on Windows and X11 (needs `xdotool`, `xprop` and `xclip` or `xsel`); on Wayland and macOS the text is typed and a notification says so once. The log notes the method and how long it took (`output via paste: 369 chars in 0.61s, ok`). A clipboard manager may keep a copy of the dictated text
- **Model** — provider-specific list (cloud only)
- **CPU threads** (Local only) — sherpa-onnx worker threads. 4 is the sweet spot on typical CPUs; more brings little benefit and starves the rest of the system.
- **Min hold to send** — recordings shorter than this duration are discarded. The default is 2.0 s, so a short press of Ctrl / Alt / Shift does not produce text. Set it to 0 to keep every recording.
- **Names and terms** — one per line. A term goes to Groq and OpenAI as the Whisper prompt (the local Parakeet has none) and to the written-text model as its word list. `Post Gres -> PostgreSQL` replaces the left side with the right one in every transcript, whole words, any case, with every provider. `#` starts a comment.

## Local (offline) transcription

Selecting the **Local (Parakeet DE, CPU offline)** provider gives you German dictation with no network at all. On first selection Settings shows a "Download model (~640 MB)" button — the ONNX weights come from the pinned HuggingFace revision of [`flozen1981/parakeet-primeline-onnx`](https://huggingface.co/flozen1981/parakeet-primeline-onnx) and land in `~/.local/share/dictate/models/parakeet-primeline-onnx/` (Windows: `%LOCALAPPDATA%\Dictate\models\parakeet-primeline-onnx\`). While it runs, a progress bar shows the bytes so far, the speed and the time left (`212 / 640 MB · 14.2 MB/s · about 30 s left`); the Gemma download for written text shows the same.

Latency on a modest desktop CPU (measured on a Ryzen 9 workstation, 4 sherpa-onnx threads): about 50 ms decode for a 2 s clip, 100 ms for a 5 s clip. Model load + warmup happens once in the background at Dictate startup (~0.8 s). The same model runs unchanged on Windows through the `sherpa-onnx` wheel (measured: 0.6 s decode for a 9 s clip, 4.6 s load + warmup).

Attribution (CC-BY-4.0): [primeline](https://huggingface.co/flozen1981/parakeet-primeline-onnx) (fine-tune), [NVIDIA](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) (base model), [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (runtime).

## Written text (optional polishing)

People speak differently from how they write. With **Settings → Written text → "Turn the dictation into written text"** the transcript goes through a small local language model before it is typed:

- Filler words (äh, also, halt, quasi, …), false starts and repetitions are removed, self-corrections keep only the corrected version
- Punctuation, capitalisation and spelling are fixed, "neuer Absatz" / "neue Zeile" become real breaks
- Meaning, wording, tone and the form of address stay. A question stays a question
- **Names and terms**: a list of words the recognizer gets wrong by sound (your name, product names, jargon). The model replaces sound-alikes with the listed spelling, e.g. "Parakit" → "Parakeet"
- **Your style**: paste a few of your own texts into the "How you write" box and the model matches that voice
- **Per window**: one line per destination, e.g. `linkedin = Beruflich, aber locker. Kurze Absätze.` The word on the left is looked for in the title and program name of the window that will receive the text. `* = …` is the default. (Window titles are not available on GNOME Wayland, the default applies there.)

**Pie menu — pick a mode while you speak.** With the hotkey held, move the mouse a little in a direction (or tap an arrow key): a translucent circle at the pointer shows the configured modes, by default *English* at the top, *Email* to the lower right and *Short message* to the lower left, with *Standard* in the centre. Release, and the dictation is written that way — translated, as an email with placeholders like `[Name]`, as a message cut to the essentials, whatever the mode's instruction says. Emails end after the body because most mail programs add the signature; to have one added anyway, enter it under *Email signature* in Settings. Any mode with `{signature}` in its instructions gets that text word for word. Only the direction counts, so the pointer may leave the circle; no movement means plain written text. A click on a place picks it for good: the circle folds into a small pill beside the pointer (a red dot while recording, the mode, the number of windows), the pointer is free to click through windows and tabs, and the release takes the picked mode. Clicking into a window without a pick folds the circle too, and the release then types as spoken. To change your mind, rest the pointer on the pill: the circle opens there again; click another place (the centre for *Verbatim*), or move away to fold it back. Modes are one line each in Settings (`English = Translate the text into natural English.`), up to eight, the first at 12 o'clock. In toggle mode the circle shows from the first press to the second, and everything above works the same. On GNOME Wayland no window can be drawn at the pointer, so the current mode is shown in the shell's own on-screen display (the volume pill) instead; the gesture itself works the same. The choice never depends on the picture: the main window shows which mode was applied.

Nothing is downloaded on its own. When you switch the feature on and no model is installed, Dictate asks whether you already run one (then it only sends requests there) or whether it should download llama.cpp and Gemma 4; the download button asks once more with the exact size and the free space on the disk.

This is a helper, never a gate: if the model is still loading, too slow (default limit 8 s) or not installed, the raw transcript is typed and a notification says so. The tray menu has a quick on/off switch. The main window shows the written text and, below it, what was said.

**Already running a model?** Set "Model source" to *A server that is already running* and enter the base URL of any OpenAI-compatible server — Ollama (`http://127.0.0.1:11434/v1`), LM Studio (`http://127.0.0.1:1234/v1`), your own `llama-server`, vLLM — plus the model name it expects (e.g. `gemma4:e2b`) and an API key if it wants one. "Test connection" lists the models the server offers. Dictate then downloads nothing and starts nothing; it only sends the prompt. Text leaves your machine only if that URL points to another one.

**What runs underneath** (built-in source): [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server` from a pinned release build, started by Dictate as a child process on `127.0.0.1` and stopped with it, plus a pinned GGUF of [Gemma 4](https://huggingface.co/collections/google/gemma-4) (Apache 2.0). Both are downloaded from Settings into `~/.local/share/dictate/` (Windows: `%LOCALAPPDATA%\Dictate\`) — nothing is installed system-wide, no Python packages are added. Choices:

| Model | Download | Notes |
|---|---|---|
| Gemma 4 E2B, QAT Q4_0 (default) | 3.4 GB | Google's own 4-bit quantisation. Fast, fits any GPU and runs on a CPU |
| Gemma 4 E2B, Q8_0 | 5 GB | Best E2B quality |
| Gemma 4 E4B, QAT Q4_0 | 5.2 GB | Smarter on convoluted sentences |
| Gemma 4 E4B, Q8_0 | 8 GB | Best quality |

"Run on" picks the llama.cpp build: **Auto** uses the NVIDIA CUDA build when an NVIDIA driver is present (CUDA 13.4 driver or newer, ~1.3 GB extra download for the CUDA runtime) and the CPU build otherwise; **Vulkan** covers AMD and Intel GPUs. Measured on an RTX 5090 with E2B Q4_0: model load 2 s at startup, 0.1–0.6 s per dictation. On a CPU expect a few seconds for a long dictation; set "Give up after" accordingly.

The polished text is logged only as a character count, like everything else.

## Ask your bot (optional)

With an agent set up in **Settings → Bot** (a bot service such as Hermes or Ollama, your Claude Code, or your Pi), the circle offers **"Ask your bot"**: hold the hotkey, move onto it, ask your question, release. The answer appears in a window next to the pointer (Copy, Insert into the window you were in, Close). Moving further out opens arcs: with more than one agent the first picks which one (Local or Server, Claude, Pi), then Claude's model, then how long it thinks: Off, Short, Normal, Thorough (default: the setting). "Ask your bot" can be placed on the circle before an agent exists; the place stays empty until one is set up.

With pictures on, "Ask your bot" sends the picture from its upper half and none from its lower half. On a circle of 6 or 8 places it takes two places instead: **Ask with picture** and **Ask without picture**.

Closing an answer window while it waits stops the question. Claude Code needs the internet: without it the window says so at once instead of waiting.

Each question opens its own window, headed with the program and window it was asked in ("Brave · Paid YouTube Collaboration — Proton Mail"); earlier answers stay open and can be dragged aside. Drafts the bot writes (an email, a message) get their own Copy and Insert. The field at the bottom takes a follow-up ("write that I can only start in September"): type it, or dictate while the window has the focus, and press Enter; "Ask your bot" in the circle sends it at once. The bot gets the whole conversation, so it changes the draft it wrote; Copy and Insert take the latest answer.

What goes with the question: program, window title and text marked in that same program (switch "Send the window with the question"), and, if switched on, a picture of the window taken when the hotkey went down ("Also send a picture of the window", off by default). Nothing is sent without a bot URL. More windows can come along: while the hotkey is held, a **double click** or a **middle click** into another window adds it (its title, marked text and picture) to the question, up to five windows in all. Without a mode picked on the circle, a question with more windows goes to the bot. In a terminal (Claude Code, Pi, Codex …) the windows go in as pictures instead: the release types the dictation, then pastes the path of each window's picture on its own, the way a file dragged into the terminal arrives, and Claude Code attaches it as an image. The pictures are kept for a day in the `shots` folder next to the log. A single left click only switches to the clicked window, for the dictation to land there, and sends nothing extra.

Any service with an OpenAI-compatible chat API works (Hermes, Open WebUI, LiteLLM, LM Studio, Ollama, n8n). The thinking level is sent as Hermes' `model_options.reasoning_effort` and as the standard `reasoning_effort`; a service that refuses either gets the question again without it.

### Recommended setup for Hermes

| Setting | Value | Why |
| --- | --- | --- |
| Bot URL | `http://127.0.0.1:8642/v1` | Hermes' API server |
| API key | `API_SERVER_KEY` from `~/.hermes/.env` | the gateway rejects requests without it (401) |
| Hermes `model.supports_vision` in `~/.hermes/config.yaml` | **`true`** | **Important for the window picture.** Hermes only passes pictures to a self-hosted model when the model is declared as seeing; otherwise it first has every picture described in text and then answers: measured 12–14 s extra per question with Qwen 3.8 27B, against 0.4 s when the model reads the picture itself. Set it whenever the main model can read images; Hermes picks the change up without a restart. |
| Hermes `agent.image_input_mode` | `native` | The same for pictures arriving through Hermes' own chat platforms (Telegram, web UI); API requests follow `supports_vision`. |
| Thinking | Off or Short | Hermes' own `reasoning_effort` (e.g. medium) made a short question spend most of its time thinking; Brepper asks per request, so Hermes keeps its own setting for everything else. |

## Wayland notes

On Wayland (GNOME Mutter in particular) the compositor does not forward global key events to XWayland, so `pynput`'s X-based listener sees nothing. Dictate works around this by reading `/dev/input/event*` directly via `evdev`. The `install.sh` script sets this up. Typing likewise uses `ydotool` (via `/dev/uinput`) because `xdotool` cannot type into native Wayland windows.

If a hotkey silently does nothing after install, the two things to check are:

1. `groups | grep input` — you must be in the `input` group in the current session. A fresh login is required; on Ubuntu the "Log out" menu item is often hidden when only one account exists, use `gnome-session-quit --logout --no-prompt` or reboot.
2. The Dictate GUI window has a status label. If it never turns "Recording" while you hold the hotkey, evdev is not receiving events. If it turns "Recording" but not "Transcribing" when you release, your microphone is not producing audio — see the troubleshooting section.

## Troubleshooting

**A dictation went nowhere**

- Every recording leaves one line in `~/.local/state/dictate/dictate.log` (Windows: `%LOCALAPPDATA%\Dictate\dictate.log`) — length, peak level, characters, decode time, never the text. A failed one also raises a desktop notification: no audio frames, silent microphone (`peak` under 300 of 32768), nothing recognised, recording cancelled by another key or mouse button while the hotkey was held, or typing failed
- The local Parakeet model cannot take more than 400 s in one pass; recordings over 90 s are split at a pause and decoded in pieces. Quiet audio is raised in level before decoding, and a piece that still comes back empty is retried in 20 s parts
- A recording that had sound but produced no text, or whose transcription failed with an error (network down, HTTP 5xx, the local recognizer did not load), is saved as a WAV in `~/.local/state/dictate/failed/` (Windows: `%LOCALAPPDATA%\Dictate\failed\`), so the failure can be replayed. This is your own voice on disk: only the newest 3 are kept, nothing is uploaded, and you can delete the folder at any time. A recording under 0.5 s is reported as "too short", not as a silent microphone

**Hotkey does nothing / status never changes to "Recording..."**

- Verify `groups | grep input` in the same terminal you launched Dictate from
- Check the launcher output for `keyboard listener: evdev`. If it says `evdev unavailable (...) falling back to pynput`, evdev could not open `/dev/input/event*` and pynput will be silently blind on Wayland

**Status turns to "Transcribing..." but never returns to "Ready" (or comes back with empty text)**

- Your PipeWire default source may point at a device that is not currently plugged in. `wpctl status` shows both the runtime default (`*` next to a source) and the *configured* default at the bottom (`Default Configured Node Names`). If the configured default is a mic you have unplugged, `sd.rec()` will hang instead of falling back
- Fix with `wpctl set-default <ID>` for a live source, or pick an input in GNOME Sound Settings

**Text is transcribed (visible in the "Last transcription" pane) but nothing appears in your target window**

- `ydotool` is missing or `/dev/uinput` is not writable. Reinstall with `sudo apt install ydotool` and confirm `python3 -c 'import os; os.open("/dev/uinput", os.O_WRONLY)'` succeeds. On systemd systems membership in `input` should be enough
- ydotool 1.x (Arch, newer Debian) needs its daemon: `systemctl --user enable --now ydotool.service`. Without it `ydotool type` fails and the notification says `Typing failed (ydotool exit 1)`
- On a non-US layout under GNOME Wayland `ydotool` sends US key positions, so `y`/`z` swap and umlauts break. `wtype` types layout-correct text but GNOME does not implement the protocol it needs (KDE and wlroots compositors do). For GNOME the cleanest way around it is a model that produces correct text and **Paste** on X11; on GNOME Wayland there is no fix inside Dictate yet
- Under X11 with **Paste** selected nothing arrives and the notification says pasting is not possible: install `xclip` (or `xsel`) and `xprop`

**GUI freezes for a few seconds when releasing the hotkey**

- Should not happen since the audio-stop + transcribe pipeline runs in a worker thread. If it does, check the launcher stderr for exceptions

**Windows**

- The log says `keyboard listener: pynput` on every start; there is no evdev here and nothing to set up
- Hotkey does nothing while a program that runs *as Administrator* has the focus: Windows does not deliver keyboard hooks from a normal process to elevated windows. Start Dictate from an elevated PowerShell if you need to dictate into such a program
- Status turns "Recording..." but every dictation reports a silent microphone: check *Settings → Privacy & security → Microphone → Let desktop apps access your microphone*, and that the right device is the default input in *Settings → System → Sound*
- No console window means no stderr. Everything worth knowing is in `%LOCALAPPDATA%\Dictate\dictate.log`; to see live output run `.venv\Scripts\python.exe gui.py` instead of the shortcut

See `WAYLAND_NOTES.md` for the longer story of the four combined bugs that had to be untangled to make this work on GNOME Wayland with NVIDIA.

## CLI variant

There is also a headless `dictate.py` (unchanged from initial release, uses `pynput` + `xdotool` directly) that reads the API key from the `GROQ_API_KEY` environment variable:

```bash
export GROQ_API_KEY=gsk_...
python3 dictate.py --mode ptt --key f9
```

The CLI variant only works on X11 for the reasons described above. Use `gui.py` on Wayland.

## Configuration file

`~/.config/dictate/config.json` (Windows: `%APPDATA%\Dictate\config.json`):

```json
{
  "ui_language": "auto",
  "provider": "parakeet_local",
  "api_key": "gsk_...",
  "openai_api_key": "sk-...",
  "mode": "ptt",
  "key": "f9",
  "model": "parakeet-primeline-int8",
  "threshold": 2.0,
  "output_method": "paste",
  "disable_capslock": true,
  "vocabulary": "Anna Schmidt\nParakeet\nPost Gres -> PostgreSQL",
  "local_stt_num_threads": 4,
  "polish_enabled": false,
  "polish_backend": "builtin",
  "polish_external_url": "http://127.0.0.1:11434/v1",
  "polish_external_model": "",
  "polish_external_key": "",
  "polish_model": "gemma4-e2b-q4",
  "polish_device": "auto",
  "polish_threads": 4,
  "polish_timeout": 8.0,
  "polish_style": "",
  "polish_signature": "",
  "polish_default_instructions": "",
  "polish_profiles": [{"match": "linkedin", "instructions": "Beruflich, aber locker."}],
  "polish_modes": [{"name": "English", "instructions": "Translate the text into natural English."}]
}
```

`polish_model` is one of `gemma4-e2b-q4`, `gemma4-e2b-q8`, `gemma4-e4b-q4`, `gemma4-e4b-q8`; `polish_device` one of `auto`, `cuda`, `vulkan`, `cpu`. `polish_profiles: null` and an empty `polish_default_instructions` use the built-in examples.

For `provider`, valid values are `"parakeet_local"` (the default on a fresh install), `"groq"`, `"openai"`, or `"dictate_server"` (with `server_url` and `server_token`; the former `yorik` values are carried over). A config without a `provider` entry comes from before providers existed and stays on Groq.

## Phone and other devices: the Dictate server

`server/` turns the recognizer into a small HTTP service for your own devices: run it on your PC (`python -m server serve`, with your Gemma polishing on the GPU) or let `server/install-server.sh` set up a VPS with Headscale, so a phone reaches it through a private WireGuard network. The desktop provider "Dictate server" uses it today; the Android app is the next step. Everything about the server is in [server/README.md](../server/README.md). `output_method` is `"paste"` (default) or `"type"`. `capslock_managed` is written by Dictate itself: it remembers that Dictate added `caps:none`, so only then is it removed again. An older `polish_vocabulary` entry is carried over into `vocabulary` on the next start.

The phone asks its agent through the PC as well: "Ask Hermes" (or another bot) for every person who has one, and "Ask Claude" / "Ask Pi" with the Claude Code and Pi set up on this PC. Claude and Pi run with the owner's accounts and files, so only the devices the owner marked as theirs when setting them up see and reach them; anyone else gets a refusal (403), with no fallback. The phone names the agent in the request (`brepper_backend`), `/api/modes` lists whom it may ask (`bots`), and the answer streams back with its steps, its cards and Claude's permission card ([server/agents.py](../server/agents.py)). The log notes who asked which agent, never the question or the answer.

### What the PC sees of others

What another person dictates through your PC belongs to them. The PC recognizes the speech and sends the text back; it keeps no text of theirs, and the log notes only the device's name, the seconds of audio and the number of characters. What it does keep are usage numbers: dictations, seconds of audio and words per device and day, for 30 days (`server-usage.json`). "Connect devices" shows them per device for the last 7 and 30 days, numbers only. With "Count usage per person" switched off (`usage_per_person: false`) the PC keeps and shows only totals over all people and drops the names from the file; in a company, numbers per person can count as suited to monitoring employees (in Germany § 87 (1) no. 6 BetrVG, a matter for the works council).

A person's dictations go into your history only when both sides say yes: you set "Keep dictations on this PC" for their device to "Ask", and they agree on their device. The phone shows a card, another desktop a dialog; no answer is no. The device list shows "Off", "Asked", "Allowed" or "Declined". Setting it back to "Off" forgets the answer, and the person can take their yes back at any time. Kept dictations appear in the history with a phone or computer mark and the device's name, can be filtered ("All / This PC / Phones / Other computers") and count separately in the statistics. Your history never goes to a device. Each device can read what applies to it at `GET /api/privacy`: that usage is counted (per person or as totals), whether you ask to keep its dictations, and whether its bot keeps the conversations (a Hermes profile on this PC does).

## Tests

```bash
uv pip install --python .venv/bin/python pytest
.venv/bin/python -m pytest tests
```

The tests cover the pure parts (vocabulary, paste shortcut per window, download progress, the Caps Lock option handling, the Copilot key folding) and need neither a display nor a microphone.

## License

GNU Affero General Public License 3.0 or later, with additional terms on
attribution and the name "Brepper". See [LICENSE](../LICENSE),
[LICENSE-ADDITIONAL-TERMS](../LICENSE-ADDITIONAL-TERMS) and
[THIRD_PARTY_LICENSES.md](../THIRD_PARTY_LICENSES.md).

You may use, study, change and share Brepper. A changed version you pass on
or offer over a network must stay open under the same license, keep the
line "Based on Brepper by Dirk Winiecki" in its About screen, and carry a
name of its own.
