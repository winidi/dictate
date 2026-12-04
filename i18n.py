"""UI language: English (the source strings) or German.

tr(text, **values) looks the English source string up in DE and fills in
{placeholders} afterwards, so numbers and paths never end up inside the
dictionary keys. A string without a translation is returned as it is, so a
missing entry shows English rather than breaking anything.

"auto" follows the system: the Windows UI language, or LANG on Linux.
"""
import locale
import os
import sys

LANGUAGES = [("auto", "System"), ("en", "English"), ("de", "Deutsch")]

_lang = "en"


def system_language():
    try:
        if sys.platform == "win32":
            import ctypes
            lid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "de" if (lid & 0xFF) == 0x07 else "en"
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            v = os.environ.get(var)
            if v:
                return "de" if v.lower().startswith("de") else "en"
        loc = locale.getlocale()[0] or ""
        return "de" if loc.lower().startswith("de") else "en"
    except Exception:
        return "en"


def set_language(code):
    global _lang
    _lang = system_language() if code in (None, "", "auto") else code


def language():
    return _lang


def tr(text, **values):
    t = DE.get(text, text) if _lang == "de" else text
    return t.format(**values) if values else t


DE = {
    # --- Settings: transcription tab ---------------------------------------
    "Brepper Dictate — Settings": "Brepper Dictate — Einstellungen",
    "Language:": "Sprache:",
    "Provider:": "Anbieter:",
    "show": "zeigen",
    "Base URL of a Dictate server (server/ in the repository) on your own PC\n"
    "or VPS, usually reached over Tailscale/Headscale: http://<name or IP>:8000.\n"
    "The token comes from `dictate-server add <name>` on that machine.":
        "Basis-URL eines Dictate-Servers (server/ im Repository) auf dem eigenen PC\n"
        "oder VPS, meist über Tailscale/Headscale erreichbar: http://<Name oder IP>:8000.\n"
        "Das Token kommt von `dictate-server add <name>` auf dieser Maschine.",
    "Push-to-talk (hold key)": "Push-to-talk (Taste halten)",
    "Toggle (tap to start, tap to stop)": "Umschalten (tippen für Start, tippen für Stopp)",
    "Mode:": "Modus:",
    "Hotkey:": "Hotkey:",
    "Model:": "Modell:",
    "Local model:": "Lokales Modell:",
    "sherpa-onnx CPU thread count. 4 = best latency/resource balance on\n"
    "this system; more brings little. Changing this rebuilds the recognizer.":
        "Anzahl der CPU-Threads für sherpa-onnx. 4 ist der beste Kompromiss aus\n"
        "Latenz und Auslastung; mehr bringt wenig. Eine Änderung baut den Erkenner neu auf.",
    "CPU threads:": "CPU-Threads:",
    "Recording starts immediately on press; release sends for transcription.\n"
    "If you release before this duration, the recording is discarded. 0 =\n"
    "always send. Recommended ~2.0s when bound to Ctrl/Alt/Shift so brief\n"
    "taps and shortcuts don't transcribe.":
        "Die Aufnahme startet beim Drücken; Loslassen schickt sie zur Erkennung.\n"
        "Lässt du vor dieser Dauer los, wird die Aufnahme verworfen. 0 = immer\n"
        "senden. Empfohlen ~2,0 s bei Strg/Alt/Umschalt als Hotkey, damit kurze\n"
        "Tastendrücke und Tastenkombinationen nichts auslösen.",
    "Min hold to send:": "Mindestens halten:",
    "Test API key": "API-Key testen",
    "Transcription": "Erkennung",
    "Written text": "Schrifttext",
    "{label} API key:": "{label} API-Key:",
    "Runs entirely offline on your CPU. Models: parakeet-primeline (German) or NVIDIA "
    "Parakeet TDT 0.6B v3 (25 languages, it finds the language itself), each ~650 MB, "
    "CC-BY-4.0. Attribution: primeline · NVIDIA · "
    "<a href='https://github.com/k2-fsa/sherpa-onnx'>k2-fsa/sherpa-onnx</a>.":
        "Läuft komplett offline auf der CPU. Modelle: parakeet-primeline (Deutsch) oder NVIDIA "
        "Parakeet TDT 0.6B v3 (25 Sprachen, erkennt die Sprache selbst), je ~650 MB, "
        "CC-BY-4.0. Nennung: primeline · NVIDIA · "
        "<a href='https://github.com/k2-fsa/sherpa-onnx'>k2-fsa/sherpa-onnx</a>.",
    "Runs entirely offline on your CPU. Model: parakeet-primeline "
    "(German, ~640 MB, CC-BY-4.0). Attribution: primeline · NVIDIA · "
    "<a href='https://github.com/k2-fsa/sherpa-onnx'>k2-fsa/sherpa-onnx</a>.":
        "Läuft komplett offline auf der CPU. Modell: parakeet-primeline "
        "(Deutsch, ~640 MB, CC-BY-4.0). Nennung: primeline · NVIDIA · "
        "<a href='https://github.com/k2-fsa/sherpa-onnx'>k2-fsa/sherpa-onnx</a>.",
    "OpenAI key: <a href='https://platform.openai.com/api-keys'>platform.openai.com/api-keys</a>.":
        "OpenAI-Key: <a href='https://platform.openai.com/api-keys'>platform.openai.com/api-keys</a>.",
    "Get a free Groq API key at <a href='https://console.groq.com'>console.groq.com</a>.":
        "Einen kostenlosen Groq-API-Key gibt es auf <a href='https://console.groq.com'>console.groq.com</a>.",
    "sherpa-onnx not installed — run: pip install sherpa-onnx huggingface_hub":
        "sherpa-onnx ist nicht installiert — ausführen: pip install sherpa-onnx huggingface_hub",
    "Download model (~640 MB)": "Modell herunterladen (~640 MB)",
    "Installed and ready.": "Installiert und bereit.",
    "Re-download model": "Modell erneut herunterladen",
    "Not installed.": "Nicht installiert.",
    "Downloading...": "Lade herunter...",
    "Starting download...": "Download startet...",
    "Installed.": "Installiert.",
    "Written text is now switched on and saved. Hold the hotkey to see the circle.":
        "Schrifttext ist jetzt eingeschaltet und gespeichert. Halte die Diktiertaste, dann erscheint der Kreis.",
    "Download failed: {err}": "Download fehlgeschlagen: {err}",
    "Retry download": "Download wiederholen",
    "Enter an API key first.": "Bitte zuerst einen API-Key eingeben.",
    "Testing...": "Teste...",
    # Ask your bot (bot.py, settings tab "Bot")
    "Bot": "Bot",
    "Bot URL:": "Bot-URL:",
    "Ask your bot": "Frag deinen Bot",
    "No internet connection. Claude Code needs one; ask again once you are online, or ask your local bot.":
        "Keine Internetverbindung. Claude Code braucht eine; frag noch einmal, sobald du online bist, oder frag "
        "deinen lokalen Bot.",
    "Ask Claude": "Frag Claude",
    "Local": "Lokal",
    "Server": "Server",
    "\"Ask your bot\" shows in the circle once an agent is set up: Hermes, Claude Code, Pi or any OpenAI-compatible server.":
        "„Frag deinen Bot“ erscheint im Kreis, sobald ein Agent eingerichtet ist: Hermes, Claude Code, Pi oder ein "
        "beliebiger OpenAI-kompatibler Server.",
    "Set up an agent": "Agent einrichten",
    "On this computer":
        "Auf diesem PC",
    "Looking for agents on this computer…":
        "Suche nach Agenten auf diesem PC …",
    "Look again":
        "Erneut suchen",
    "Claude Code is not installed yet. To use it, paste this into {shell}, then type claude there once to sign in with your Claude account:":
        "Claude Code ist noch nicht installiert. Dafür das hier in {shell} einfügen, dann dort einmal claude eingeben und mit deinem Claude-Konto anmelden:",
    "{name} runs at {url}, but wants a key: enter it below.":
        "{name} läuft unter {url}, braucht aber einen Schlüssel: unten eintragen.",
    "{name} runs at {url}.":
        "{name} läuft unter {url}.",
    "Found here:":
        "Hier gefunden:",
    "No agent found on this computer. Enter one below, or install Claude Code.":
        "Auf diesem PC wurde kein Agent gefunden. Trag unten einen ein oder installiere Claude Code.",
    "Set up agent and circle…":
        "Agent und Kreis einrichten …",
    "{name} is installed.":
        "{name} ist installiert.",
    "Use it":
        "Verwenden",
    "In use":
        "Wird verwendet",
    "Set up agent and circle now (about two minutes)":
        "Agent und Kreis jetzt einrichten (etwa zwei Minuten)",
    "Not now: dictate as spoken":
        "Jetzt nicht: wörtlich diktieren",
    "Dictating works. Brepper can do more while you hold the key:":
        "Diktieren klappt. Brepper kann mehr, während du die Taste hältst:",
    "• Ask your own agent (Claude Code, Hermes, Pi, Ollama …) about the windows you double-click.\n• Turn what you say into written text, an email or English.\n• Choose what sits on the circle, up to eight places.":
        "• Deinen eigenen Agenten fragen (Claude Code, Hermes, Pi, Ollama …), zu den Fenstern, die du doppelklickst.\n• Aus dem Gesagten Schrifttext, eine E-Mail oder Englisch machen.\n• Selbst bestimmen, was im Kreis liegt, bis zu acht Plätze.",
    "Later any time: \"Set up agent and circle…\" in the tray menu.":
        "Später jederzeit: „Agent und Kreis einrichten …“ im Menü des Tray-Symbols.",
    "More, if you like":
        "Mehr, wenn du willst",
    "Talk to your agent (optional)":
        "Mit deinem Agenten sprechen (optional)",
    "Your circle":
        "Dein Kreis",
    "\"Ask your bot\" in the circle sends what you say, with the windows you double-click, to your own agent. Brepper has looked for agents on this computer: pick one with \"Use it\", or install Claude Code. Several at once is fine: the circle then lets you pick. Nothing to use? Just go on with Next.":
        "„Frag deinen Bot“ im Kreis schickt, was du sagst, mit den Fenstern, die du doppelklickst, an deinen eigenen Agenten. Brepper hat auf diesem PC nach Agenten gesucht: Wähle einen mit „Verwenden“ oder installiere Claude Code. Mehrere gleichzeitig gehen auch, dann wählst du im Kreis. Nichts dabei? Dann einfach auf „Weiter“.",
    "Email, English, short message and your own modes need a small language model. Brepper can download one (Gemma 4) or use the Ollama or LM Studio you already run. Without one, the text stays as spoken: just go on with Next.":
        "E-Mail, Englisch, Kurznachricht und eigene Modi brauchen ein kleines Sprachmodell. Brepper kann eins laden (Gemma 4) oder dein laufendes Ollama oder LM Studio nutzen. Ohne Modell bleibt der Text wörtlich: dann einfach auf „Weiter“.",
    "Pick how many places the circle has (4, 6 or 8) and drag entries onto them. \"Ask your bot\" goes on the left by itself once an agent is set up. Everything here can be changed later under Settings > Circle.":
        "Wähle, wie viele Plätze der Kreis hat (4, 6 oder 8), und zieh Einträge darauf. „Frag deinen Bot“ landet von selbst links, sobald ein Agent eingerichtet ist. Alles hier lässt sich später unter Einstellungen > Kreis ändern.",
    "Written-text model":
        "Schreibhilfe-Modell",
    "Choose on the circle, like \"Ask your bot\"":
        "Im Kreis wählen, wie bei „Frag deinen Bot“",
    "My entry":
        "Mein Eintrag",
    "+ Own entry":
        "+ Eigener Eintrag",
    "Name:":
        "Name:",
    "What should happen to your words? E.g. \"Rewrite this as a formal letter.\" or \"Put this on my to-do list.\"":
        "Was soll mit deinen Worten passieren? Z. B. „Schreib das als formellen Brief.“ oder „Setz das auf meine To-do-Liste.“",
    "Instructions:":
        "Anweisung:",
    "Goes to:":
        "Geht an:",
    "Answer window (Insert, follow-ups)":
        "Antwortfenster (Einfügen, Nachfragen)",
    "Typed straight in where the cursor is":
        "Direkt an der Schreibmarke eintippen",
    "Answer:":
        "Antwort:",
    "Remove this entry":
        "Diesen Eintrag entfernen",
    "Translates what you said into {language}, with the written-text model.":
        "Übersetzt das Gesagte auf {language}, mit dem Schreibhilfe-Modell.",
    "Your bot (Hermes, Ollama …)":
        "Dein Bot (Hermes, Ollama …)",
    "Click an entry to see what it does. Your own entries can go to the written-text model or to one of your agents.":
        "Klick auf einen Eintrag, um zu sehen, was er tut. Eigene Einträge können an das Schreibhilfe-Modell oder an einen deiner Agenten gehen.",
    "empty answer":
        "leere Antwort",
    "{agent} (not set up)":
        "{agent} (nicht eingerichtet)",
    "Typed as spoken: {agent} did not answer ({err})":
        "Wörtlich getippt: {agent} hat nicht geantwortet ({err})",
    "Tidies what you said into written text (punctuation, no filler words), with the written-text model.":
        "Macht aus dem Gesagten sauberen Schrifttext (Satzzeichen, ohne Füllwörter), mit dem Schreibhilfe-Modell.",
    "Asks your agent: what you say, with the windows you double-click. The answer shows in a window at the pointer. Set up agents on the Bot page.":
        "Fragt deinen Agenten: was du sagst, mit den Fenstern, die du doppelklickst. Die Antwort erscheint in einem Fenster am Mauszeiger. Agenten richtest du auf der Seite „Bot“ ein.",
    "Asks your agent without a picture of the window: for \"put this on my list\" and the like.":
        "Fragt deinen Agenten ohne Bild des Fensters: für „setz das auf meine Liste“ und Ähnliches.",
    "Not on the circle yet: drag it onto a place above, or choose more places.":
        "Noch nicht im Kreis: zieh ihn oben auf einen Platz, oder wähle mehr Plätze.",
    "Ask with picture": "Fragen mit Bild",
    "Ask without picture": "Fragen ohne Bild",
    "Places:": "Plätze:",
    "{n} places": "{n} Plätze",
    "Claude Code on this computer": "Claude Code auf diesem PC",
    "Claude Code in \"Ask your bot\": your own Claude Code, with your Claude login":
        "Claude Code in „Frag deinen Bot“: dein eigenes Claude Code, mit deiner Claude-Anmeldung",
    "A second bot next to the one above, for when you want it: Brepper starts the program\nclaude on this computer for each question, with your own login (Pro, Max). It gets\nthe same window context, web search, and the tools in {file}.\nIt shows in \"Ask your bot\" in the circle.":
        "Ein zweiter Bot neben dem oben, wenn du ihn willst: Brepper startet für jede Frage das\nProgramm claude auf diesem PC, mit deiner eigenen Anmeldung (Pro, Max). Es bekommt\ndenselben Fensterinhalt, die Websuche und die Werkzeuge aus {file}.\nEs erscheint im Kreis unter „Frag deinen Bot“.",
    "Use my own Claude setup: my connectors (e.g. Gmail), skills and settings":
        "Mein eigenes Claude nutzen: meine Verbindungen (z. B. Gmail), Skills und Einstellungen",
    "Claude then brings what you set up for it: the connectors you added at claude.ai\n(Gmail, Calendar, Drive …), your own MCP servers and skills. So \"answer this email\"\ncan draft the answer. It answers a little slower, as it has more to read.\nEach tool asks once in the answer window (Allow once / Always allow). It still\ncannot change files or run programs on this computer.":
        "Claude bringt dann mit, was du dafür eingerichtet hast: die Verbindungen aus claude.ai\n(Gmail, Kalender, Drive …), deine eigenen MCP-Server und Skills. So kann „antworte auf\ndiese Mail“ die Antwort entwerfen. Es antwortet etwas langsamer, weil es mehr zu lesen hat.\nJedes Werkzeug fragt einmal im Antwortfenster (Einmal erlauben / Immer erlauben).\nDateien ändern oder Programme starten kann es auf diesem PC weiterhin nicht.",
    "Forget the tools allowed for good ({n})": "Dauerhaft erlaubte Werkzeuge vergessen ({n})",
    "Forgotten when you save": "Beim Speichern vergessen",
    "Claude would like to use": "Claude möchte das nutzen",
    "Allow once": "Einmal erlauben",
    "Always allow": "Immer erlauben",
    "Allowed, go on.": "Erlaubt, mach weiter.",
    "Allowed": "Erlaubt",
    "Continue in terminal": "Im Terminal weiter",
    "Opens this conversation in a terminal, with everything said so far.":
        "Öffnet dieses Gespräch in einem Terminal, mit allem, was bisher gesagt wurde.",
    "The conversation goes on in the terminal.": "Das Gespräch geht im Terminal weiter.",
    "Copied: {command}. Paste it into a terminal on the computer Hermes runs on.":
        "Kopiert: {command}. In ein Terminal auf dem Rechner einfügen, auf dem Hermes läuft.",
    "No terminal found. Copied: {command}": "Kein Terminal gefunden. Kopiert: {command}",
    "New profile …": "Neues Profil …",
    "A new Hermes profile for {name}: its own key, memory and sessions, your model, and only tools that stay inside it.":
        "Ein neues Hermes-Profil für {name}: eigener Schlüssel, eigenes Gedächtnis und eigene Gespräche, dein Modell und nur Werkzeuge, die im Profil bleiben.",
    "No Hermes profile with its own key yet: make one with New profile …":
        "Noch kein Hermes-Profil mit eigenem Schlüssel: eins anlegen mit Neues Profil …",
    "Lock this profile": "Dieses Profil abriegeln",
    "Brepper cannot check what the profile {profile} may do: {err}":
        "Brepper kann nicht prüfen, was das Profil {profile} darf: {err}",
    "every tool": "alle Werkzeuge",
    "Through Brepper the profile {profile} may reach this whole computer ({tools}): your files and keys too. Lock it first, so it keeps to its own things.":
        "Über Brepper kann das Profil {profile} auf diesen ganzen Rechner zugreifen ({tools}), auch auf deine Dateien und Schlüssel. Riegle es erst ab, damit es bei seinen eigenen Sachen bleibt.",
    "Locked: through Brepper {profile} now has only web search, its own memory, sessions, skills and to-do list, and its own MCP servers.":
        "Abgeriegelt: Über Brepper hat {profile} jetzt nur noch Websuche, eigenes Gedächtnis, eigene Gespräche, Skills und Aufgaben und seine eigenen MCP-Server.",
    "New Hermes profile": "Neues Hermes-Profil",
    "Name of the profile (lowercase letters and digits):": "Name des Profils (Kleinbuchstaben und Ziffern):",
    "Profile {profile} is made: its own key, your model, only its own things. Restart Hermes once (hermes gateway restart) so that it answers for it.":
        "Profil {profile} ist angelegt: eigener Schlüssel, dein Modell, nur seine eigenen Sachen. Hermes einmal neu starten (hermes gateway restart), damit es dafür antwortet.",
    "Ask Pi": "Frag Pi",
    "Pi on this computer": "Pi auf diesem PC",
    "Pi in \"Ask your bot\": your own Pi (pi.dev), with the model you set up for it":
        "Pi in „Frag deinen Bot“: dein eigenes Pi (pi.dev), mit dem Modell, das du dort eingerichtet hast",
    "Brepper starts the program pi on this computer for each question, with the model\nyou set up in Pi (a subscription, an API key or a model on this computer). It gets\nthe same window context. It shows in \"Ask your bot\" in the circle.":
        "Brepper startet für jede Frage das Programm pi auf diesem PC, mit dem Modell, das du\nin Pi eingerichtet hast (Abo, API-Schlüssel oder ein Modell auf diesem PC). Es bekommt\ndenselben Fensterinhalt. Es erscheint im Kreis unter „Frag deinen Bot“.",
    "Use my own Pi setup: my extensions, skills and MCP servers":
        "Mein eigenes Pi nutzen: meine Erweiterungen, Skills und MCP-Server",
    "Pi then brings what you set up for it, so it can reach your mail or calendar.\nPi does not ask before it uses a tool. It still cannot change files or run\nprograms on this computer.":
        "Pi bringt dann mit, was du dafür eingerichtet hast, und kommt so an Mail oder Kalender.\nPi fragt nicht, bevor es ein Werkzeug nutzt. Dateien ändern oder Programme starten\nkann es auf diesem PC weiterhin nicht.",
    "empty = Pi's default model": "leer = Pis Standardmodell",
    "A model as Pi names it, e.g. anthropic/claude-sonnet-5-5 or local/qwen3.8-27b (pi --list-models).":
        "Ein Modell so, wie Pi es nennt, z. B. anthropic/claude-sonnet-5-5 oder local/qwen3.8-27b (pi --list-models).",
    "Pi model:": "Pi-Modell:",
    "Pi is not installed on this computer. Install it from pi.dev, set up a model once by typing pi in a terminal, then open these settings again.":
        "Pi ist auf diesem PC nicht installiert. Installieren über pi.dev, einmal im Terminal pi eingeben und ein Modell einrichten, dann diese Einstellungen neu öffnen.",
    "Also send a picture of the window (the bot needs a model that reads images)":
        "Auch ein Bild des Fensters senden (der Bot braucht ein Modell, das Bilder liest)",
    "Taken when the hotkey goes down, sent only with \"Ask your bot\".\n"
    "Whatever the window shows goes to the bot address above.\n"
    "Hermes: set model.supports_vision: true, otherwise every picture is\n"
    "first described in text, which takes many seconds (see README).":
        "Aufgenommen beim Drücken der Taste, gesendet nur mit „Frag deinen Bot\".\n"
        "Was das Fenster zeigt, geht an die Bot-Adresse oben.\n"
        "Hermes: model.supports_vision: true setzen, sonst wird jedes Bild\n"
        "erst in Text beschrieben, und das dauert viele Sekunden (siehe README).",
    "as the service is set up": "wie im Dienst eingestellt",
    "as set up in Claude Code": "wie in Claude Code eingestellt",
    "as set up in Pi": "wie in Pi eingestellt",
    "maximum": "maximal",
    "How long Claude thinks before it answers, unless you pick it in the circle.":
        "Wie lange Claude nachdenkt, bevor es antwortet, außer du wählst es im Kreis.",
    "How long Pi thinks before it answers, unless you pick it in the circle.":
        "Wie lange Pi nachdenkt, bevor es antwortet, außer du wählst es im Kreis.",
    "off — fastest": "aus — am schnellsten",
    "short": "kurz",
    "normal": "normal",
    "Thinking:": "Nachdenken:",
    "thorough": "gründlich",
    "Off": "Aus",
    "Short": "Kurz",
    "Normal": "Normal",
    "Thorough": "Gründlich",
    "Maximum": "Maximal",
    "With picture": "Mit Bild",
    # Cards from the bot's tools under the answer (cards.py)
    "Mon": "Mo", "Tue": "Di", "Wed": "Mi", "Thu": "Do", "Fri": "Fr", "Sat": "Sa", "Sun": "So",
    "… and {n} more": "… und {n} weitere",
    "all day": "ganztägig",
    "(no title)": "(ohne Titel)",
    "due {day}": "fällig {day}",
    "overdue": "überfällig",
    "Email prepared, not sent": "E-Mail vorbereitet, nicht gesendet",
    "Email sent": "E-Mail gesendet",
    "Done": "Erledigt",
    "Please confirm": "Bitte bestätigen",
    "I mean {who}.": "Ich meine {who}.",
    "Which one do you mean?": "Wen meinst du?",
    "Attachments": "Anhänge",
    "Filed in Paperless": "In Paperless abgelegt",
    "Letter drafted": "Brief entworfen",
    "Invoice drafted, no number yet": "Rechnung entworfen, noch ohne Nummer",
    "Quote drafted, no number yet": "Angebot entworfen, noch ohne Nummer",
    "Still missing on the sheet: {what}": "Auf dem Blatt fehlt noch: {what}",
    "Address not known": "Adresse unbekannt",
    "Nobody has written to {address} yet.": "An {address} wurde noch nie geschrieben.",
    "Did you mean:": "Meintest du:",
    "Say or type the right address.": "Sag oder tippe die richtige Adresse.",
    "WhatsApp drafted, not sent": "WhatsApp entworfen, nicht gesendet",
    "Photos": "Fotos",
    "Welcome to Brepper": "Willkommen bei Brepper",
    "I have a code from another Brepper PC": "Ich habe einen Code von einem anderen Brepper-PC",
    "dictate://… (from the workstation: Connect devices → Computer)": "dictate://… (vom Arbeitsplatz: Geräte verbinden → Computer)",
    "That PC then does the speech recognition, the written text and the bot for this one.": "Dieser PC übernimmt dann Spracherkennung, geschriebenen Text und Bot für diesen hier.",
    "Everything on this PC (offline, free)": "Alles auf diesem PC (offline, kostenlos)",
    "Downloads the speech recognition once (~640 MB). Nothing leaves this PC.": "Lädt einmal die Spracherkennung herunter (~640 MB). Nichts verlässt diesen PC.",
    "Set it up myself (cloud service, own server, bot)": "Selbst einrichten (Cloud-Dienst, eigener Server, Bot)",
    "All settings, step by step.": "Alle Einstellungen, Schritt für Schritt.",
    "Found on the clipboard.": "In der Zwischenablage gefunden.",
    "This key starts a dictation, in any program.": "Diese Taste startet ein Diktat, in jedem Programm.",
    "Hold the key while speaking, let go: the text appears": "Taste beim Sprechen halten, loslassen: der Text erscheint",
    "Tap to start, tap again to stop": "Einmal tippen zum Starten, nochmal zum Beenden",
    "While holding, move the mouse a little in one direction to choose what happens to the text: written text, a translation, or a question to your bot.": "Beim Halten die Maus ein Stück in eine Richtung bewegen, um zu wählen, was mit dem Text passiert: geschriebener Text, eine Übersetzung oder eine Frage an deinen Bot.",
    "Your words appear here.": "Hier erscheinen deine Worte.",
    "Everything else, any time: Settings in the Brepper window or the tray menu.": "Alles Weitere jederzeit: Einstellungen im Brepper-Fenster oder im Tray-Menü.",
    "How should Brepper work?": "Wie soll Brepper arbeiten?",
    "Which key?": "Welche Taste?",
    "Try it": "Ausprobieren",
    "Click into the field, hold {key}, say a sentence and let go.": "Klick in das Feld, halte {key}, sag einen Satz und lass los.",
    "Click into the field, tap {key}, say a sentence and tap it again.": "Klick in das Feld, tippe {key}, sag einen Satz und tippe nochmal.",
    "That is not a code from \"Connect devices\". It starts with dictate://": "Das ist kein Code aus „Geräte verbinden“. Er beginnt mit dictate://",
    "The speech recognition is still loading; you can try it once it is there.": "Die Spracherkennung lädt noch; ausprobieren geht, sobald sie da ist.",
    "Ready.": "Bereit.",
    "Loading the speech recognition: {status}": "Spracherkennung wird geladen: {status}",
    "Copy invitation": "Einladung kopieren",
    "A message with the download link and the code, to send to the person (only to them: whoever has the code can use this PC's Dictate).": "Eine Nachricht mit Download-Link und Code für die Person (nur an sie: wer den Code hat, kann Dictate auf diesem PC nutzen).",
    "Copy this code there and start Brepper: the first start finds it by itself (later: Settings → General → <b>Use a workstation</b>).": "Dort diesen Code kopieren und Brepper starten: Der erste Start findet ihn von selbst (später: Einstellungen → Allgemein → <b>Arbeitsplatz verwenden</b>).",
    "You can use Brepper Dictate with my PC:": "Du kannst Brepper Dictate mit meinem PC nutzen:",
    "1. Install it: {url}": "1. Installieren: {url}",
    "2. Copy this whole message and start Brepper. It finds the code by itself.": "2. Diese ganze Nachricht kopieren und Brepper starten. Es findet den Code von selbst.",
    "You also need the Tailscale app (tailscale.com/download), signed in as: {account}": "Du brauchst außerdem die Tailscale-App (tailscale.com/download), angemeldet als: {account}",
    "Brepper asks you once to sign in to Tailscale in the browser, with the same account as my PC.": "Brepper bittet dich einmal, dich im Browser bei Tailscale anzumelden, mit demselben Konto wie mein PC.",
    "File": "Datei",
    "Loading…": "Lädt…",
    "Open in browser": "Im Browser öffnen",
    "This link has expired. Ask again for the file.": "Der Link ist abgelaufen. Frag noch einmal nach der Datei.",
    "The file could not be loaded.": "Die Datei ließ sich nicht laden.",
    "… {n} more pages in the browser": "… {n} weitere Seiten im Browser",
    "Already in Paperless": "Schon in Paperless",
    "visible to {who}": "sichtbar für {who}",
    "only you": "nur dich",
    "the parents": "die Eltern",
    "everyone at home": "alle zu Hause",
    "the business": "die Firma",
    "To:": "An:",
    "Subject:": "Betreff:",
    "From:": "Von:",
    "Text:": "Text:",
    "Edit": "Bearbeiten",
    "Edit email": "E-Mail bearbeiten",
    "The bot prepares the email again with your changes. Nothing is sent yet.":
        "Der Bot bereitet die E-Mail mit deinen Änderungen neu vor. Gesendet wird noch nichts.",
    "Prepare the email again with exactly this, word for word, without rewording anything; do not send it yet.":
        "Bereite die E-Mail genau so neu vor, Wort für Wort, ohne etwas umzuformulieren; noch nicht senden.",
    "Keep the attachments: {files}": "Die Anhänge bleiben: {files}",
    "Attachment:": "Anhang:",
    "Events": "Termine",
    "Tasks": "Aufgaben",
    "Contacts": "Kontakte",
    "Documents": "Dokumente",
    "Bills": "Rechnungen",
    # Each person's bot (person_bot.py)
    "Bot…": "Bot …",
    "Bot for {name}": "Bot für {name}",
    "Who answers when {name} uses \"Ask your bot\" on their devices. The keys stay on this workstation.":
        "Wer antwortet, wenn {name} auf den eigenen Geräten „Frag deinen Bot“ nutzt. Die Schlüssel bleiben auf "
        "dieser Workstation.",
    "(none set up)": "(keiner eingerichtet)",
    "A Hermes profile on this workstation": "Ein Hermes-Profil auf dieser Workstation",
    "No Hermes profile with its own key found (hermes profile create <name>).":
        "Kein Hermes-Profil mit eigenem Schlüssel gefunden (hermes profile create <name>).",
    "Another connection (OpenAI-compatible)": "Eine andere Verbindung (OpenAI-kompatibel)",
    "Address:": "Adresse:",
    "Key:": "Schlüssel:",
    "Model:": "Modell:",
    "empty = the server's default": "leer = Standard des Servers",
    "No bot": "Kein Bot",
    "Test": "Testen",
    "Testing …": "Teste …",
    "Connected.": "Verbunden.",
    "Not reachable: {err}": "Nicht erreichbar: {err}",
    "The key is not accepted.": "Der Schlüssel wird nicht angenommen.",
    "The server answered HTTP {code}.": "Der Server antwortete mit HTTP {code}.",
    "That Hermes profile has no API key.": "Dieses Hermes-Profil hat keinen API-Schlüssel.",
    "Enter the address of the connection.": "Gib die Adresse der Verbindung ein.",
    "no bot": "kein Bot",
    "bot: Hermes profile {name}": "Bot: Hermes-Profil {name}",
    "bot: own connection": "Bot: eigene Verbindung",
    "bot: yours (the workstation's)": "Bot: deiner (der Workstation)",
    "Yours: this workstation's bot": "Deiner: der Bot dieser Workstation",
    "Only for your own devices: this bot knows you, your memory, calendar and mail.":
        "Nur für deine eigenen Geräte: Dieser Bot kennt dich, deine Erinnerungen, Termine und Mails.",
    "Belongs to:": "Gehört:",
    "me": "mir",
    "someone else": "jemand anderem",
    "Hermes profile {name}": "Hermes-Profil {name}",
    "Until you choose, this device gets no bot. \"Me\": your bot, which knows your memory, calendar and mail. "
    "\"Someone else\": their own Hermes profile or no bot.":
        "Bis du wählst, bekommt dieses Gerät keinen Bot. „Mir“: dein Bot, der deine Erinnerungen, Termine und Mails "
        "kennt. „Jemand anderem“: das eigene Hermes-Profil der Person oder kein Bot.",
    "{name} uses your bot.": "{name} nutzt deinen Bot.",
    "{name} reaches only the Hermes profile {profile}.": "{name} erreicht nur das Hermes-Profil {profile}.",
    "{name} gets no bot. A Hermes profile of their own: hermes profile create <name>, then \"Bot…\" in the list "
    "below.":
        "{name} bekommt keinen Bot. Ein eigenes Hermes-Profil: hermes profile create <name>, dann unten in der Liste "
        "„Bot …“.",
    "The workstation gives this computer no bot (there: Connect devices, \"Bot…\").":
        "Die Workstation gibt diesem Computer keinen Bot (dort: Geräte verbinden, „Bot …“).",
    "Without picture": "Ohne Bild",
    "How long the bot thinks before it answers, unless you pick it in the circle:\n"
    "move past \"Ask your bot\" into the outer arc. Off answers fastest.":
        "Wie lange der Bot vor der Antwort nachdenkt, wenn du es nicht im Kreis wählst:\n"
        "über „Frag deinen Bot\" hinaus in den äußeren Bogen ziehen. Aus antwortet am schnellsten.",
    # Updates (updater.py)
    "Check for updates": "Nach Updates suchen",
    "Brepper Dictate — update": "Brepper Dictate — Update",
    "Brepper Dictate {version} is ready.": "Brepper Dictate {version} ist da.",
    "You have {current}. Install now? Dictate restarts afterwards.":
        "Du hast {current}. Jetzt installieren? Dictate startet danach neu.",
    "Install": "Installieren",
    "Update source:": "Update-Quelle:",
    "brepper.com (leave empty)": "brepper.com (leer lassen)",
    "Where Dictate looks for updates. Leave empty for the releases on brepper.com.\n"
    "Developers can enter a local folder with test builds (file:///...).":
        "Wo Dictate nach Updates schaut. Leer lassen für die Versionen von brepper.com.\n"
        "Entwickler können einen lokalen Ordner mit Testbauten eintragen (file:///...).",
    "Install update to {version}": "Update auf {version} installieren",
    "Update {version}": "Update {version}",
    "Brepper Dictate {version} is ready. Tray menu → Install update.":
        "Brepper Dictate {version} ist da. Tray-Menü → Update installieren.",
    "Brepper Dictate is up to date ({version}).": "Brepper Dictate ist aktuell ({version}).",
    "Downloading update {version}...": "Lade Update {version} ...",
    "Update failed: {err}": "Update fehlgeschlagen: {err}",
    "This copy of Dictate cannot update itself.": "Diese Dictate-Installation kann sich nicht selbst aktualisieren.",
    "The update feed names an odd file: {name}": "Die Update-Liste nennt eine ungültige Datei: {name}",
    "Could not read the update feed: {err}": "Die Update-Liste ließ sich nicht lesen: {err}",
    "The update is not signed with the Dictate key. Nothing was installed.":
        "Das Update ist nicht mit dem Dictate-Schlüssel signiert. Es wurde nichts installiert.",
    "The update file is missing from the signed list. Nothing was installed.":
        "Die Update-Datei fehlt in der signierten Liste. Es wurde nichts installiert.",
    "The download does not match its signature. Nothing was installed.":
        "Der Download passt nicht zur Signatur. Es wurde nichts installiert.",
    "Installing the update failed: {why}": "Die Installation des Updates ist fehlgeschlagen: {why}",
    "Send the window with the question (program, title, browser address, marked text)":
        "Fenster mit der Frage senden (Programm, Titel, Browser-Adresse, markierter Text)",
    "Insert": "Einfügen",
    "Closes this window and inserts the answer where the cursor was.":
        "Schließt dieses Fenster und fügt die Antwort dort ein, wo der Cursor war.",
    "Closes this window and inserts the draft where the cursor was.":
        "Schließt dieses Fenster und fügt den Entwurf dort ein, wo der Cursor war.",
    "Closes this window and inserts only this text where the cursor was.":
        "Schließt dieses Fenster und fügt nur diesen Text dort ein, wo der Cursor war.",
    "Copies only this text.": "Kopiert nur diesen Text.",
    "Asking...": "Frage läuft ...",
    "The bot sent an empty answer.": "Der Bot hat eine leere Antwort geschickt.",
    "Saved.": "Gespeichert.",
    "leave empty if the service has only one": "leer lassen, wenn der Dienst nur eines hat",
    "Optional: \"Ask your bot\" in the circle sends a spoken question, together with the "
    "program and window title you were in and any marked text, to your own assistant "
    "and shows the answer at the pointer. Any service with an OpenAI-compatible chat API "
    "works: Hermes, Open WebUI, LiteLLM, LM Studio, Ollama, n8n. Without a URL there is "
    "no bot and nothing is sent.":
        "Optional: „Frag deinen Bot\" im Kreis schickt eine gesprochene Frage zusammen mit dem "
        "Programm und Fenstertitel, in dem du warst, und markiertem Text an deinen eigenen "
        "Assistenten und zeigt die Antwort am Mauszeiger. Jeder Dienst mit OpenAI-kompatibler "
        "Chat-Schnittstelle geht: Hermes, Open WebUI, LiteLLM, LM Studio, Ollama, n8n. Ohne URL "
        "gibt es keinen Bot und es wird nichts gesendet.",
    "Base URL of the chat API, usually ending in /v1.\n"
    "Hermes: http://127.0.0.1:8642/v1   Ollama: http://127.0.0.1:11434/v1\n"
    "Your question and the window context go to this address.":
        "Basis-URL der Chat-Schnittstelle, meist mit /v1 am Ende.\n"
        "Hermes: http://127.0.0.1:8642/v1   Ollama: http://127.0.0.1:11434/v1\n"
        "Deine Frage und der Fensterkontext gehen an diese Adresse.",
    "Your bot at {url} does not answer. Is it running?": "Dein Bot unter {url} antwortet nicht. Läuft er?",
    "Your bot took too long to answer.": "Dein Bot hat zu lange für die Antwort gebraucht.",
    "Your bot did not accept the key. Check it in Settings → Bot.":
        "Dein Bot hat den Schlüssel nicht angenommen. Prüfe ihn unter Einstellungen → Bot.",
    "Your bot answered with error {code}.": "Dein Bot hat mit Fehler {code} geantwortet.",
    "Your bot answered with error {code}: {detail}": "Dein Bot hat mit Fehler {code} geantwortet: {detail}",
    "Asking your bot failed: {err}": "Die Frage an deinen Bot ist fehlgeschlagen: {err}",
    # The phone asks Claude / Pi through this PC (server/agents.py)
    "Claude and Pi on this PC are only for the owner's devices.":
        "Claude und Pi auf diesem PC sind nur für die Geräte des Besitzers da.",
    "{agent} is not installed on this PC.": "{agent} ist auf diesem PC nicht installiert.",
    "{agent} is switched off on this PC. Switch it on in Brepper: Settings → Bot.":
        "{agent} ist auf diesem PC ausgeschaltet. Einschalten in Brepper: Einstellungen → Bot.",
    "{agent} is busy right now, try again in a moment.": "{agent} ist gerade beschäftigt, gleich nochmal versuchen.",
    "{agent} could not be started on this PC.": "{agent} ließ sich auf diesem PC nicht starten.",
    "API key works.": "API-Key funktioniert.",
    "API key rejected.": "API-Key abgelehnt.",
    # provider / model labels from core.PROVIDERS
    "Dictate server (own PC or VPS)": "Dictate-Server (eigener PC oder VPS)",
    "Local (Parakeet, CPU offline)": "Lokal (Parakeet, CPU offline)",
    "Parakeet v3 (25 languages: English, Polish, French … int8)": "Parakeet v3 (25 Sprachen: Englisch, Polnisch, Französisch … int8)",
    "whisper-large-v3-turbo (fastest)": "whisper-large-v3-turbo (am schnellsten)",
    "whisper-large-v3 (most accurate)": "whisper-large-v3 (am genauesten)",
    "gpt-4o-mini-transcribe (fast · cheap)": "gpt-4o-mini-transcribe (schnell · günstig)",
    "gpt-4o-transcribe (best quality)": "gpt-4o-transcribe (beste Qualität)",
    "whisper-1 (classic)": "whisper-1 (klassisch)",
    "The server's model (Parakeet, CPU)": "Das Modell des Servers (Parakeet, CPU)",
    "parakeet-primeline (German, int8)": "parakeet-primeline (Deutsch, int8)",

    # --- Settings: written-text tab ---------------------------------------
    "Written text through the modes of the pie menu (without a mode the dictation is typed as spoken)":
        "Schrifttext über die Modi im Kreis (ohne Modus wird das Diktat wie gesprochen eingefügt)",
    "Optional. A local Gemma 4 model (llama.cpp) removes filler words and\n"
    "false starts, fixes punctuation and spelling, and keeps your wording.\n"
    "If the model is slow or missing, the raw transcript is typed instead.":
        "Optional. Ein lokales Gemma-4-Modell (llama.cpp) entfernt Füllwörter und\n"
        "Versprecher, korrigiert Zeichensetzung und Rechtschreibung und behält deine\n"
        "Formulierungen. Ist das Modell langsam oder fehlt es, wird der Rohtext getippt.",
    "Built-in — Dictate downloads llama.cpp and a Gemma 4 model":
        "Eingebaut — Dictate lädt llama.cpp und ein Gemma-4-Modell herunter",
    "A server that is already running (Ollama, LM Studio, llama-server, vLLM …)":
        "Ein bereits laufender Server (Ollama, LM Studio, llama-server, vLLM …)",
    "Model source:": "Modellquelle:",
    "Base URL of an OpenAI-compatible server, usually ending in /v1.\n"
    "Ollama: http://127.0.0.1:11434/v1   LM Studio: http://127.0.0.1:1234/v1\n"
    "llama-server: http://127.0.0.1:8080/v1   vLLM: http://host:8000/v1\n"
    "Text leaves this machine only if the URL points to another one.":
        "Basis-URL eines OpenAI-kompatiblen Servers, meist mit /v1 am Ende.\n"
        "Ollama: http://127.0.0.1:11434/v1   LM Studio: http://127.0.0.1:1234/v1\n"
        "llama-server: http://127.0.0.1:8080/v1   vLLM: http://host:8000/v1\n"
        "Text verlässt diesen Rechner nur, wenn die URL auf einen anderen zeigt.",
    "Server URL:": "Server-URL:",
    "e.g. gemma4:e2b — leave empty if the server serves one model":
        "z. B. gemma4:e2b — leer lassen, wenn der Server nur ein Modell bedient",
    "Model name:": "Modellname:",
    "optional": "optional",
    "API key:": "API-Key:",
    "Test connection": "Verbindung testen",
    "Where llama.cpp runs the model.\n"
    "GPU: much faster, usually well under a second per dictation; the model\n"
    "    stays in VRAM (about 2.5 GB for E2B) while Dictate runs.\n"
    "CPU: works on any machine, but slower — expect a second or more per\n"
    "    dictation and several seconds for a long one, depending on the CPU.\n"
    "    Raise \"Give up after\" accordingly.\n"
    "Auto picks the NVIDIA build when an NVIDIA driver is present, else CPU.\n"
    "Changing this downloads the matching llama.cpp build (CUDA ~1.3 GB,\n"
    "Vulkan ~150 MB, CPU ~30 MB) and restarts the model.":
        "Wo llama.cpp das Modell ausführt.\n"
        "GPU: wesentlich schneller, meist deutlich unter einer Sekunde pro Diktat;\n"
        "    das Modell bleibt im VRAM (etwa 2,5 GB bei E2B), solange Dictate läuft.\n"
        "CPU: läuft auf jedem Rechner, aber langsamer — eine Sekunde oder mehr pro\n"
        "    Diktat, mehrere Sekunden bei langen, je nach Prozessor.\n"
        "    \"Aufgeben nach\" entsprechend erhöhen.\n"
        "Auto nimmt den NVIDIA-Build, wenn ein NVIDIA-Treiber da ist, sonst CPU.\n"
        "Ein Wechsel lädt den passenden llama.cpp-Build (CUDA ~1,3 GB,\n"
        "Vulkan ~150 MB, CPU ~30 MB) und startet das Modell neu.",
    "Run on:": "Ausführen auf:",
    "CPU threads for llama-server. Only matters when running on the CPU.":
        "CPU-Threads für llama-server. Nur relevant bei Ausführung auf der CPU.",
    "If the model takes longer than this, the raw transcript is typed.":
        "Braucht das Modell länger, wird der Rohtext getippt.",
    "Give up after:": "Aufgeben nach:",
    "Runtime + model:": "Laufzeit + Modell:",
    "Download": "Herunterladen",
    "Names and terms — one per line (optional). Fixes words the recognizer spells by sound:":
        "Namen und Begriffe — einer pro Zeile (optional). Korrigiert Wörter, die die Erkennung nach Gehör schreibt:",
    "How you write — paste a few of your own texts (optional):":
        "So schreibst du — ein paar eigene Texte einfügen (optional):",
    "Your own messages, posts or mails. The model matches this voice.":
        "Eigene Nachrichten, Beiträge oder Mails. Das Modell übernimmt diesen Ton.",
    "Per window — one line each, \"word in window title = instructions\"; \"* = ...\" is the default:":
        "Pro Fenster — eine Zeile je Ziel, \"Wort im Fenstertitel = Anweisung\"; \"* = ...\" ist der Standard:",
    "The word on the left is looked for in the title and program name of the\n"
    "window that will receive the text (case does not matter). The first\n"
    "match wins. On GNOME Wayland the window title is not available, so\n"
    "the default line is used there.":
        "Das Wort links wird in Titel und Programmname des Fensters gesucht, das\n"
        "den Text bekommt (Groß-/Kleinschreibung egal). Der erste Treffer gewinnt.\n"
        "Auf GNOME Wayland ist der Fenstertitel nicht verfügbar, dort gilt die\n"
        "Standardzeile.",
    "Pie menu — hold the hotkey and move the mouse towards a mode (or tap an arrow key). "
    "One per line, \"Name = instructions\"; empty = no pie menu:":
        "Kreismenü — Hotkey halten und die Maus Richtung Modus bewegen (oder eine Pfeiltaste tippen). "
        "Eine Zeile je Modus, \"Name = Anweisung\"; leer = kein Kreismenü:",
    "Email signature (optional) — added word for word below the email. "
    "Leave empty if your mail program adds one:":
        "E-Mail-Signatur (optional) — wird wörtlich unter die E-Mail gesetzt. "
        "Leer lassen, wenn dein Mailprogramm sie selbst einfügt:",
    "Best regards\nYour name": "Viele Grüße\nDein Name",
    "Added to every mode with {signature} in its instructions, like the Email mode.":
        "Wird an jeden Modus mit {signature} in der Anweisung angehängt, zum Beispiel an E-Mail.",
    "The first mode sits at 12 o'clock, the rest follow clockwise. No\n"
    "movement = as spoken, on one line. Only the direction counts, the pointer\n"
    "may leave the circle. Arrow keys pick the nearest segment; with a\n"
    "modifier as hotkey prefer the mouse, since Ctrl+Arrow also reaches\n"
    "the program you are typing into.":
        "Der erste Modus liegt auf 12 Uhr, die weiteren folgen im Uhrzeigersinn.\n"
        "Keine Bewegung = wie gesprochen, in einer Zeile. Nur die Richtung zählt, der Zeiger\n"
        "darf den Kreis verlassen. Pfeiltasten wählen das nächste Segment; mit\n"
        "einer Modifier-Taste als Hotkey lieber die Maus nehmen, weil Strg+Pfeil\n"
        "auch im Zielprogramm ankommt.",
    "Not available on this platform.": "Auf dieser Plattform nicht verfügbar.",
    "Installed and ready (llama.cpp {build}, {device}).": "Installiert und bereit (llama.cpp {build}, {device}).",
    "Re-download": "Erneut herunterladen",
    "Not installed. Download is about {need} GB; {free} GB free on disk.":
        "Nicht installiert. Download etwa {need} GB; {free} GB frei auf der Platte.",
    "Download (~{need} GB)": "Herunterladen (~{need} GB)",
    "Brepper Dictate — written text": "Brepper Dictate — Schrifttext",
    "Written text needs a language model.": "Schrifttext braucht ein Sprachmodell.",
    "Do you already run one (Ollama, LM Studio, llama-server, vLLM …)? Then Dictate "
    "only sends requests to it and downloads nothing.\n\n"
    "Otherwise Dictate can download llama.cpp and Gemma 4 (about {need} GB) into "
    "{dir}. Nothing is downloaded until you confirm.":
        "Läuft bei dir schon eines (Ollama, LM Studio, llama-server, vLLM …)? Dann schickt "
        "Dictate nur Anfragen dorthin und lädt nichts herunter.\n\n"
        "Sonst kann Dictate llama.cpp und Gemma 4 (etwa {need} GB) nach {dir} laden. "
        "Ohne deine Bestätigung wird nichts heruntergeladen.",
    "Use my running server": "Meinen laufenden Server nutzen",
    "Download Gemma 4 ({need} GB)": "Gemma 4 herunterladen ({need} GB)",
    "Brepper Dictate — download": "Brepper Dictate — Download",
    "Download about {need} GB (llama.cpp {build} for {device} and {model}) into\n"
    "{dir}?\n\n{free} GB free on that disk.":
        "Etwa {need} GB herunterladen (llama.cpp {build} für {device} und {model}) nach\n"
        "{dir}?\n\n{free} GB frei auf dieser Platte.",
    # device labels from polish.DEVICES
    "Auto (GPU if an NVIDIA driver is found, else CPU)": "Auto (GPU, wenn ein NVIDIA-Treiber da ist, sonst CPU)",
    "NVIDIA GPU (CUDA 13.4 driver or newer)": "NVIDIA-GPU (CUDA-13.4-Treiber oder neuer)",
    "Any GPU (Vulkan)": "Beliebige GPU (Vulkan)",
    "CPU only": "Nur CPU",
    "Auto (the Mac's graphics chip)": "Automatisch (der Grafikchip des Macs)",
    # model labels from polish.MODELS
    "Gemma 4 E2B — QAT Q4_0 (3.4 GB, fast, fits any GPU/CPU)": "Gemma 4 E2B — QAT Q4_0 (3,4 GB, schnell, passt auf jede GPU/CPU)",
    "Gemma 4 E2B — Q8_0 (5 GB, best E2B quality)": "Gemma 4 E2B — Q8_0 (5 GB, beste E2B-Qualität)",
    "Gemma 4 E4B — QAT Q4_0 (5.2 GB, smarter, still quick)": "Gemma 4 E4B — QAT Q4_0 (5,2 GB, klüger, noch schnell)",
    "Gemma 4 E4B — Q8_0 (8 GB, best quality)": "Gemma 4 E4B — Q8_0 (8 GB, beste Qualität)",

    # --- Main window ----------------------------------------------------------
    "Settings": "Einstellungen",
    "Ready": "Bereit",
    "Last transcription:": "Letzte Erkennung:",
    "Show window": "Fenster anzeigen",
    "Written text (polish)": "Schrifttext (Aufbereitung)",
    "Quit": "Beenden",
    "Polishing...": "Aufbereiten...",
    "Polishing is on but not installed — open Settings": "Schrifttext ist an, aber nicht installiert — Einstellungen öffnen",
    "Polishing: {err}": "Aufbereitung: {err}",
    "Optional: {label}": "Optional: {label}",
    "Push-to-talk": "Push-to-talk",
    "Toggle": "Umschalten",
    "     Min hold: {thr}s": "     Mindestens halten: {thr}s",
    "     Written text: on": "     Schrifttext: an",
    "Mode: {mode}     Hotkey: {key}     Model: {model}{thr}{pol}": "Modus: {mode}     Hotkey: {key}     Modell: {model}{thr}{pol}",
    "Cancelled (combo)": "Abgebrochen (Tastenkombination)",
    "Recording cancelled after {held}s — another key or mouse button was pressed":
        "Aufnahme nach {held}s abgebrochen — eine andere Taste oder Maustaste wurde gedrückt",
    "Discarded (held {dur}s)": "Verworfen ({dur}s gehalten)",
    "Verbatim": "Wörtlich",
    "{n} windows": "{n} Fenster",
    "1 window": "1 Fenster",
    "Window": "Fenster",
    "by Dirk Winiecki": "von Dirk Winiecki",
    "Free software under the GNU AGPL 3.0, without any warranty.": "Freie Software unter der GNU AGPL 3.0, ohne jede Gewährleistung.",
    "Source code": "Quellcode",
    "License": "Lizenz",
    "Additional terms": "Zusatzbedingungen",
    "Third-party licenses": "Lizenzen anderer",
    "Spanish": "Spanisch",
    "French": "Französisch",
    "Italian": "Italienisch",
    "Turkish": "Türkisch",
    "Polish": "Polnisch",
    "empty": "leer",
    "Reset the circle": "Kreis zurücksetzen",
    "Drag an entry onto a place of the circle. Drag it off the circle to empty the place.": "Zieh einen Eintrag auf einen Platz im Kreis. Zieh ihn aus dem Kreis heraus, um den Platz zu leeren.",
    "English": "Englisch",
    "Email": "E-Mail",
    "Short message": "Kurznachricht",
    "Recording... ({name})": "Aufnahme... ({name})",
    "Recording...": "Aufnahme...",
    "No API key — open Settings": "Kein API-Key — Einstellungen öffnen",
    "Microphone: {err}": "Mikrofon: {err}",
    "Transcribing...": "Erkenne...",
    "No audio captured — check the microphone": "Kein Audio aufgenommen — Mikrofon prüfen",
    "microphone was silent": "Mikrofon war stumm",
    "no speech recognised": "keine Sprache erkannt",
    "Nothing transcribed ({secs}s) — {why}": "Nichts erkannt ({secs}s) — {why}",
    "Typed as spoken — polishing skipped: {err}": "Wie gesprochen getippt — Aufbereitung übersprungen: {err}",
    "— as spoken{tag}: {raw}": "— wie gesprochen{tag}: {raw}",
    "Error: {msg}": "Fehler: {msg}",
    "Brepper Dictate keeps running in the background and still reacts to its key. "
    "Its icon in the notification area brings the window back; Quit is in the "
    "icon's menu.":
        "Brepper Dictate läuft im Hintergrund weiter und reagiert weiter auf die Taste. "
        "Über das Symbol im Infobereich holst du das Fenster zurück; Beenden steht im Menü "
        "des Symbols.",
    "Brepper Dictate is already running": "Brepper Dictate läuft bereits",
    "Brepper Dictate is already running.": "Brepper Dictate läuft bereits.",

    # --- core / polish / local_stt messages ----------------------------------
    "Typing failed ({tool} exit {code})": "Tippen fehlgeschlagen ({tool} Exit {code})",
    "Typing failed ({err})": "Tippen fehlgeschlagen ({err})",
    "Downloading model (~640 MB, one-time) ...": "Lade Modell herunter (~640 MB, einmalig) ...",
    "Model downloaded.": "Modell heruntergeladen.",
    "Unpacking {asset} ...": "Entpacke {asset} ...",
    "{label}: connection lost, resuming ...": "{label}: Verbindung verloren, setze fort ...",
    "{file}: starting ...": "{file}: startet ...",
    "not enough disk space: {need} MB needed, {free} MB free": "zu wenig Speicherplatz: {need} MB nötig, {free} MB frei",
    "No OpenAI-compatible server at {url}: {err}": "Kein OpenAI-kompatibler Server unter {url}: {err}",
    "Server is up but has no model '{model}'. It offers: {names}": "Server läuft, hat aber kein Modell '{model}'. Er bietet: {names}",
    "Server is up. Models: {names}": "Server läuft. Modelle: {names}",
    "(none listed)": "(keine gelistet)",
    "polishing is not installed": "Aufbereitung ist nicht installiert",
    "polishing model is still loading": "Modell lädt noch",
    "model returned nothing": "Modell hat nichts geliefert",
    "llama-server exited with {code} (see {log})": "llama-server hat sich mit {code} beendet (siehe {log})",
    "polishing runtime or model not installed": "Laufzeit oder Modell für die Aufbereitung nicht installiert",

    # --- Insert text by paste or key presses (#14) --------------------------
    "Insert text by:": "Text einfügen per:",
    "Paste": "Einfügen",
    "Type keys": "Tasten tippen",
    "Puts the text on the clipboard, presses the paste shortcut of the focused\n"
    "window (Ctrl+Shift+V in terminals) and restores your clipboard afterwards.\n"
    "One key press for the whole text, so long dictations arrive at once.\n"
    "Works on Windows and X11; on Wayland the text is typed instead.":
        "Legt den Text in die Zwischenablage, drückt im Zielfenster die Einfügen-\n"
        "Tastenkombination (Strg+Umschalt+V in Terminals) und stellt die Zwischenablage\n"
        "danach wieder her. Ein Tastendruck für den ganzen Text, lange Diktate kommen\n"
        "auf einmal an. Geht unter Windows und X11; unter Wayland wird getippt.",
    "Sends the text as key presses, one per character. Leaves the clipboard\n"
    "alone, but long text can take seconds to arrive in some terminals.":
        "Schickt den Text als Tastendrücke, einen je Zeichen. Lässt die Zwischenablage\n"
        "in Ruhe, aber langer Text braucht in manchen Terminals Sekunden.",
    "Pasting failed ({err})": "Einfügen fehlgeschlagen ({err})",
    "The circle with Email, Short message and translations needs written text: switch it on in Settings > Written text. Until then the text arrives as spoken.":
        "Der Kreis mit E-Mail, Kurznachricht und Übersetzungen braucht Schrifttext: Schalte ihn unter Einstellungen > Schrifttext ein. Bis dahin kommt der Text so, wie du ihn sprichst.",
    "The text is on the clipboard: Cmd+V pastes it.": "Der Text liegt in der Zwischenablage: Cmd+V fügt ihn ein.",
    "The text is in the Brepper Dictate window.": "Der Text steht im Fenster von Brepper Dictate.",
    "macOS does not let Brepper Dictate type yet. Allow it under System Settings > Privacy & Security > Accessibility, then restart Brepper Dictate.":
        "macOS lässt Brepper Dictate noch nicht tippen. Erlaube es unter Systemeinstellungen > Datenschutz & Sicherheit > Bedienungshilfen und starte Brepper Dictate danach neu.",
    "Pasting is not possible here ({err}); typing the text instead":
        "Einfügen geht hier nicht ({err}); der Text wird stattdessen getippt",
    "Typing failed: neither xdotool nor ydotool is installed":
        "Tippen fehlgeschlagen: weder xdotool noch ydotool ist installiert",

    # --- Vocabulary ----------------------------------------------------------
    "Names and terms — one per line (optional). Fixes words the recognizer "
    "spells by sound. \"Wrong -> Right\" replaces a word in every transcript:":
        "Namen und Begriffe — einer pro Zeile (optional). Korrigiert Wörter, die die "
        "Erkennung nach Gehör schreibt. \"Falsch -> Richtig\" ersetzt ein Wort in jeder Erkennung:",
    "A term is sent to Groq and OpenAI as the Whisper prompt (the local model\n"
    "has none) and given to the written-text model as its word list.\n"
    "\"Wrong -> Right\" is replaced in every transcript, whole words, any case,\n"
    "also offline. \"#\" starts a comment.":
        "Ein Begriff geht an Groq und OpenAI als Whisper-Prompt (das lokale Modell\n"
        "hat keinen) und an das Schrifttext-Modell als Wortliste.\n"
        "\"Falsch -> Richtig\" wird in jeder Erkennung ersetzt, ganze Wörter, Groß-/\n"
        "Kleinschreibung egal, auch offline. \"#\" beginnt einen Kommentar.",

    # --- Caps Lock as hotkey (#10) -------------------------------------------
    "Disable the Caps Lock function (use the key only for dictation)":
        "Feststelltaste abschalten (die Taste nur zum Diktieren nutzen)",
    "While Dictate runs, the Caps Lock function is switched off in the desktop\n"
    "(GNOME keyboard option caps:none), after turning Caps Lock itself off so it\n"
    "cannot stay on. Only with direct access to the input devices (group 'input');\n"
    "until then Caps Lock keeps working. Closing Dictate gives the function back.":
        "Solange Dictate läuft, ist die Feststellfunktion im Desktop abgeschaltet\n"
        "(GNOME-Tastaturoption caps:none), nachdem die Feststelltaste selbst ausgeschaltet\n"
        "wurde, damit sie nicht an bleibt. Nur mit direktem Zugriff auf die Eingabegeräte\n"
        "(Gruppe 'input'); bis dahin arbeitet die Feststelltaste normal. Beim Beenden\n"
        "von Dictate kommt die Funktion zurück.",
    "Needs GNOME (the gsettings tool) to change the desktop setting.":
        "Braucht GNOME (das Werkzeug gsettings), um die Desktop-Einstellung zu ändern.",
    "Caps Lock keeps its function until Dictate can read the input devices (log out and in again)":
        "Die Feststelltaste behält ihre Funktion, bis Dictate die Eingabegeräte lesen kann (ab- und wieder anmelden)",

    # --- Failed recordings, download progress --------------------------------
    "too short": "zu kurz",
    " — recording kept in {dir}": " — Aufnahme behalten in {dir}",
    "Model": "Modell",
    "{n} s": "{n} s",
    "{m} min {s} s": "{m} min {s} s",
    "{h} h {m} min": "{h} h {m} min",
    "{done} MB downloaded": "{done} MB heruntergeladen",
    "calculating time left ...": "Restzeit wird berechnet ...",
    "about {t} left": "noch etwa {t}",

    # --- Esc, last dictation, history, statistics ------------------------------
    "Cancelled (Esc)": "Abgebrochen (Esc)",
    "None": "Keine",
    "Paste last dictation:": "Letztes Diktat einfügen:",
    "Copy last dictation:": "Letztes Diktat kopieren:",
    "Paste last dictation": "Letztes Diktat einfügen",
    "Copy last dictation": "Letztes Diktat kopieren",
    "Inserts the last dictation again where the cursor is.\n"
    "The program you type into receives this key as well.":
        "Fügt das letzte Diktat noch einmal an der Schreibmarke ein.\n"
        "Das Programm, in das du schreibst, bekommt die Taste ebenfalls.",
    "Copies the last dictation to the clipboard.\n"
    "The program you type into receives this key as well.":
        "Kopiert das letzte Diktat in die Zwischenablage.\n"
        "Das Programm, in das du schreibst, bekommt die Taste ebenfalls.",
    "Keep history:": "Verlauf behalten:",
    "Off — store nothing (deletes the history)": "Aus — nichts speichern (löscht den Verlauf)",
    "Keep everything": "Alles behalten",
    "{n} days": "{n} Tage",
    "Conversations": "Gespräche",
    "Conversations with the bot": "Gespräche mit dem Bot",
    "Question": "Frage",
    "Delete": "Löschen",
    "Search in questions and answers ...": "In Fragen und Antworten suchen ...",
    "Open in Brepper": "In Brepper öffnen",
    "Opens the conversation in an answer window; a follow-up carries it on.": "Öffnet das Gespräch in einem Antwortfenster; eine Nachfrage führt es weiter.",
    "Delete all conversations": "Alle Gespräche löschen",
    "Delete all conversations with the bot on this computer?": "Alle Gespräche mit dem Bot auf diesem Computer löschen?",
    "Could not read the conversations: {err}": "Die Gespräche ließen sich nicht lesen: {err}",
    "The history is switched off in Settings; conversations are not kept either.": "Der Verlauf ist in den Einstellungen ausgeschaltet; Gespräche werden auch nicht aufbewahrt.",
    "No conversations yet. Each one with \"Ask a bot\" is kept here.": "Noch keine Gespräche. Jedes mit „Ask a bot“ wird hier aufbewahrt.",
    "{n} questions": "{n} Fragen",
    "1 question": "1 Frage",
    "1 picture attached": "1 Bild angehängt",
    "Goes after the answer: \u201c{question}\u201d": "Geht nach der Antwort raus: \u201e{question}\u201c",
    "Back into the field": "Zurück ins Feld",
    "The language model behind the bot is not reachable. Trying again in {s} s ({n} of {total}).": "Das Sprachmodell hinter dem Bot ist nicht erreichbar. Neuer Versuch in {s} s ({n} von {total}).",
    "No answer after {s} seconds. The bot or the language model behind it may not be reachable; the window keeps waiting.": "Nach {s} Sekunden noch keine Antwort. Der Bot oder das Sprachmodell dahinter ist vielleicht nicht erreichbar; das Fenster wartet weiter.",
    "{n} pictures attached": "{n} Bilder angehängt",
    "With the next question: {what}": "Mit der nächsten Frage: {what}",
    "1 picture": "1 Bild",
    "picture": "Bild",
    "{n} pictures": "{n} Bilder",
    "Remove": "Entfernen",
    "Every dictation is kept on this computer: time, program, the text as spoken\n"
    "and as written, for search, copying and statistics. Nothing leaves the machine.":
        "Jedes Diktat bleibt auf diesem Computer: Zeit, Programm, der Text wie gesprochen\n"
        "und wie geschrieben, zum Suchen, Kopieren und für die Statistik. Nichts verlässt den Rechner.",
    "History": "Verlauf",
    "History and statistics": "Verlauf und Statistik",
    "Nothing dictated yet": "Noch nichts diktiert",
    "Copied to the clipboard": "In die Zwischenablage kopiert",
    "Brepper Dictate — History": "Brepper Dictate — Verlauf",
    "The history is switched off in Settings; nothing is stored.":
        "Der Verlauf ist in den Einstellungen ausgeschaltet; es wird nichts gespeichert.",
    "Search in text, as spoken, program ...": "Suche in Text, Gesprochenem, Programm ...",
    "Time": "Zeit",
    "Program": "Programm",
    "Words": "Wörter",
    "Text": "Text",
    "As spoken": "Wie gesprochen",
    "Copy written text": "Geschriebenen Text kopieren",
    "Copy as spoken": "Gesprochenes kopieren",
    "The transcript before the written-text model changed it.":
        "Die Abschrift, bevor das Schriftsprache-Modell sie geändert hat.",
    "Insert again": "Erneut einfügen",
    "Hides this window and inserts the written text where the cursor was.":
        "Blendet dieses Fenster aus und fügt den geschriebenen Text dort ein, wo die Schreibmarke war.",
    "Delete history": "Verlauf löschen",
    "Delete the whole history on this computer?": "Den ganzen Verlauf auf diesem Computer löschen?",
    "Statistics": "Statistik",
    "Words in total:": "Wörter insgesamt:",
    "Words today:": "Wörter heute:",
    "Words this week:": "Wörter diese Woche:",
    "Words per minute:": "Wörter pro Minute:",
    "Days in a row:": "Tage in Folge:",
    "Longest run of days:": "Längste Serie:",
    "Dictations:": "Diktate:",
    "Top programs:": "Meistgenutzte Programme:",
    "Could not read the history: {err}": "Verlauf nicht lesbar: {err}",
    "No dictations yet.": "Noch keine Diktate.",
    "{secs} s audio": "{secs} s Audio",
    "{n} words": "{n} Wörter",
    "mode {name}": "Modus {name}",
    "(unknown)": "(unbekannt)",
    "Counted from the history on this computer, so from the last {n} days.":
        "Gezählt aus dem Verlauf auf diesem Computer, also aus den letzten {n} Tagen.",
    "Counted from the history on this computer.": "Gezählt aus dem Verlauf auf diesem Computer.",
    "The history is switched off, so there is nothing to count.":
        "Der Verlauf ist ausgeschaltet, daher gibt es nichts zu zählen.",
    # --- History: where a dictation came from (C2) ---------------------------
    "All": "Alle",
    "This PC": "Dieser PC",
    "Phones": "Handys",
    "Other computers": "Andere Computer",
    "Computers": "Computer",
    "From": "Von",
    "Dictated on a phone": "Auf einem Handy diktiert",
    "Dictated on a computer": "Auf einem Computer diktiert",
    "Dictations of phones and other computers are kept here only when you asked for it in "
    "\"Connect devices\" and the person agreed on their device.":
        "Diktate von Handys und anderen Computern stehen hier nur, wenn du es unter „Geräte verbinden“ "
        "angefragt hast und die Person auf ihrem Gerät zugestimmt hat.",
    "Minutes spoken:": "Minuten gesprochen:",
    "Active days:": "Aktive Tage:",
    "Time saved:": "Gesparte Zeit:",
    "about {n} min (typing at {wpm} words a minute)": "etwa {n} min (gegen Tippen mit {wpm} Wörtern pro Minute)",
    "Computers and phones:": "Computer und Handys:",
    "By device:": "Nach Gerät:",
    "{device}: {words} words, {minutes} min": "{device}: {words} Wörter, {minutes} min",
    # --- What this PC sees of other devices (C2, C3) --------------------------
    "Count usage per person": "Nutzung pro Person zählen",
    "This PC always counts how many dictations, minutes and words come in, never their text. "
    "Switched off, it keeps only totals over all people and no names. In a company, numbers per "
    "person can count as suited to monitoring employees (Germany: § 87 (1) no. 6 BetrVG, works "
    "council); this is a hint, not legal advice.":
        "Dieser PC zählt immer, wie viele Diktate, Minuten und Wörter ankommen, nie ihren Text. "
        "Ausgeschaltet behält er nur Gesamtzahlen über alle Personen und keine Namen. In einer Firma "
        "können schon Zahlen pro Person als zur Überwachung der Beschäftigten geeignet gelten "
        "(§ 87 Abs. 1 Nr. 6 BetrVG, Betriebsrat); das ist ein Hinweis, keine Rechtsberatung.",
    "Last 7 days: {d7} dictations, {m7} min · last 30 days: {d30} dictations, {m30} min, {w30} words":
        "Letzte 7 Tage: {d7} Diktate, {m7} min · letzte 30 Tage: {d30} Diktate, {m30} min, {w30} Wörter",
    "All devices together. ": "Alle Geräte zusammen. ",
    "Keep dictations on this PC:": "Diktate auf diesem PC speichern:",
    "Device from {when}: ": "Gerät vom {when}: ",
    "Ask": "Fragen",
    "Ask: the device asks its person. Only with their yes does this PC keep their dictations in its "
    "history. Without it, it only counts how much they dictate.":
        "Fragen: Das Gerät fragt seine Person. Nur mit ihrem Ja speichert dieser PC ihre Diktate in seinem "
        "Verlauf. Ohne Ja zählt er nur, wie viel sie diktiert.",
    "Asked": "Angefragt",
    "Declined": "Abgelehnt",
    # --- The workstation asks to keep this PC's dictations (store_consent.py) --
    "The PC ‚{name}‘ would like to keep your dictations in its history. Without your consent it "
    "only keeps how much you dictate.":
        "Der PC ‚{name}‘ möchte deine Diktate in seinem Verlauf speichern. Ohne deine Zustimmung "
        "speichert er nur, wie viel du diktierst.",
    "{name} no longer keeps your dictations.": "{name} speichert deine Diktate nicht mehr.",
    "Keep dictations?": "Diktate speichern?",
    "Allow": "Erlauben",
    "Do not allow": "Nicht erlauben",
    # --- Connect phone (phone_dialog.py) -------------------------------------
    "Connect phone": "Handy verbinden",
    "Dictate on your phone too, through this PC: three steps, and Dictate checks each one itself. "
    "It is free and works from anywhere.":
        "Diktiere auch auf dem Handy, über diesen PC: drei Schritte, und Dictate prüft jeden selbst. "
        "Das ist kostenlos und klappt von überall.",
    "Tailscale on this PC": "Tailscale auf diesem PC",
    "Phone access": "Handyzugang",
    "Set up the phone": "Handy einrichten",
    "Close": "Schließen",
    "Copy": "Kopieren",
    "Click to show the whole question": "Klicken: die ganze Frage zeigen",
    "Click to fold the question": "Klicken: die Frage einklappen",
    "Copied": "Kopiert",
    "Check again": "Erneut prüfen",
    "Try again": "Nochmal versuchen",
    "Checking …": "Prüfe …",
    "Waits for step 1.": "Wartet auf Schritt 1.",
    "Waits for step 2.": "Wartet auf Schritt 2.",
    "Ready. This PC is signed in as <b>{account}</b>. Your phone must sign in with this "
    "<b>same account</b>.":
        "Fertig. Dieser PC ist angemeldet als <b>{account}</b>. Dein Handy muss sich mit "
        "<b>demselben Konto</b> anmelden.",
    "Tailscale is not installed yet. Tailscale connects your phone with this PC, privately and "
    "from anywhere. It is free.":
        "Tailscale ist noch nicht installiert. Tailscale verbindet dein Handy mit diesem PC, privat "
        "und von überall. Es ist kostenlos.",
    "Install Tailscale": "Tailscale installieren",
    "Open a terminal, paste this command and press Enter. It asks for your password. Dictate "
    "notices by itself when it is done.":
        "Öffne ein Terminal, füge diesen Befehl ein und drücke Enter. Er fragt nach deinem Passwort. "
        "Dictate merkt selbst, wenn es fertig ist.",
    "Install Tailscale from its website, open it and sign in. Dictate notices by itself when it is done.":
        "Installiere Tailscale von der Webseite, öffne es und melde dich an. Dictate merkt selbst, "
        "wenn es fertig ist.",
    "Open download page": "Download-Seite öffnen",
    "Downloading Tailscale …": "Lade Tailscale herunter …",
    "Downloading Tailscale … {pct} %": "Lade Tailscale herunter … {pct} %",
    "The downloaded file is not signed by Tailscale ({signer}).":
        "Die heruntergeladene Datei ist nicht von Tailscale signiert ({signer}).",
    "Tailscale could not be installed automatically. Download it from <a href='{url}'>"
    "tailscale.com/download</a> and install it; Dictate notices by itself when it is done.":
        "Tailscale ließ sich nicht automatisch installieren. Lade es von <a href='{url}'>"
        "tailscale.com/download</a> herunter und installiere es; Dictate merkt selbst, wenn es fertig ist.",
    "The Tailscale installer is open. Windows asks whether it may make changes: click <b>Yes</b> "
    "and follow the installer. Afterwards Tailscale asks you to sign in. Dictate notices by itself "
    "when it is done.":
        "Das Tailscale-Installationsprogramm ist offen. Windows fragt, ob es Änderungen vornehmen darf: "
        "Klicke auf <b>Ja</b> und folge dem Installationsprogramm. Danach bittet Tailscale dich, dich "
        "anzumelden. Dictate merkt selbst, wenn es fertig ist.",
    "Download again": "Erneut herunterladen",
    "Tailscale is installed but not signed in yet.": "Tailscale ist installiert, aber noch nicht angemeldet.",
    "Sign in": "Anmelden",
    "Your browser opens the Tailscale sign-in. Sign in there, for example with your Google or "
    "Microsoft account. Dictate notices by itself when it is done.":
        "Dein Browser öffnet die Anmeldung von Tailscale. Melde dich dort an, zum Beispiel mit deinem "
        "Google- oder Microsoft-Konto. Dictate merkt selbst, wenn es fertig ist.",
    "No browser window? <a href='{url}'>Open the sign-in page</a>.":
        "Kein Browserfenster? <a href='{url}'>Anmeldeseite öffnen</a>.",
    "Tailscale is switched off.": "Tailscale ist ausgeschaltet.",
    "Switch on": "Einschalten",
    "Switching Tailscale on …": "Schalte Tailscale ein …",
    "Switch Tailscale on in its own window: click the Tailscale icon next to the clock and choose "
    "<b>Connect</b>.":
        "Schalte Tailscale in seinem eigenen Fenster ein: Klicke auf das Tailscale-Symbol neben der Uhr "
        "und wähle <b>Connect</b>.",
    "Tailscale is starting …": "Tailscale startet …",
    "The owner of the Tailscale network still has to approve this PC. Approve it on the Machines "
    "page, then come back.":
        "Der Besitzer des Tailscale-Netzes muss diesen PC noch freigeben. Gib ihn auf der Seite "
        "„Machines“ frei und komm dann zurück.",
    "Open Machines page": "Seite „Machines“ öffnen",
    "Tailscale is installed but not running.": "Tailscale ist installiert, läuft aber nicht.",
    "Start Tailscale": "Tailscale starten",
    "Start Tailscale from the Start menu.": "Starte Tailscale über das Startmenü.",
    "Tailscale is installed but its service is not running. Open a terminal, paste this command "
    "and press Enter:":
        "Tailscale ist installiert, aber sein Dienst läuft nicht. Öffne ein Terminal, füge diesen "
        "Befehl ein und drücke Enter:",
    "In your Tailscale account <b>MagicDNS</b> is switched off. Dictate needs it, so the phone "
    "finds this PC by its name. Open the DNS page, click <b>Enable MagicDNS</b>, then come back.":
        "In deinem Tailscale-Konto ist <b>MagicDNS</b> ausgeschaltet. Dictate braucht es, damit das "
        "Handy diesen PC über seinen Namen findet. Öffne die DNS-Seite, klicke auf <b>Enable "
        "MagicDNS</b> und komm dann zurück.",
    "Open DNS settings": "DNS-Einstellungen öffnen",
    "Dictate cannot read the state of Tailscale.": "Dictate kann den Zustand von Tailscale nicht lesen.",
    "Tailscale needs a one-time permission for Dictate. Open a terminal, paste this command and "
    "press Enter, then click <b>Check again</b>:":
        "Tailscale braucht einmalig eine Erlaubnis für Dictate. Öffne ein Terminal, füge diesen Befehl "
        "ein, drücke Enter und klicke dann auf <b>Erneut prüfen</b>:",
    "Checking Tailscale …": "Prüfe Tailscale …",
    "Starting the Dictate server …": "Starte den Dictate-Server …",
    "Sharing it in your Tailscale network …": "Gebe ihn in deinem Tailscale-Netz frei …",
    "Checking the connection …": "Prüfe die Verbindung …",
    "On. Your phone reaches Dictate at <b>{url}</b>. Phone access now starts by itself whenever "
    "Dictate starts.":
        "An. Dein Handy erreicht Dictate unter <b>{url}</b>. Der Handyzugang startet ab jetzt von "
        "selbst, wenn Dictate startet.",
    "Switch phone access off": "Handyzugang ausschalten",
    "Switch phone access on": "Handyzugang einschalten",
    "Switching phone access off …": "Schalte den Handyzugang aus …",
    "Phone access is off. Phones cannot dictate through this PC until you switch it on again.":
        "Der Handyzugang ist aus. Handys können über diesen PC erst wieder diktieren, wenn du ihn "
        "einschaltest.",
    "Parts of Dictate are missing for this. Please install Dictate again.":
        "Dafür fehlen Teile von Dictate. Bitte installiere Dictate noch einmal.",
    "For the phone Dictate needs its speech recognition on this PC (one-time download, about 640 MB).":
        "Für das Handy braucht Dictate seine Spracherkennung auf diesem PC (einmaliger Download, "
        "etwa 640 MB).",
    "Download model": "Modell herunterladen",
    "Downloading the speech recognition …": "Lade die Spracherkennung herunter …",
    "The download failed. Check the internet connection and try again.":
        "Der Download hat nicht geklappt. Prüfe die Internetverbindung und versuche es noch einmal.",
    "Another program already uses port {port}, so Dictate cannot start its server there. Close "
    "that program or restart the PC, then click <b>Check again</b>.":
        "Ein anderes Programm benutzt schon Port {port}, deshalb kann Dictate seinen Server dort nicht "
        "starten. Schließe das Programm oder starte den PC neu und klicke dann auf <b>Erneut prüfen</b>.",
    "Tailscale has to allow sharing in your network once. Click <b>Allow in browser</b> and confirm "
    "it there; Dictate then continues by itself.":
        "Tailscale muss das Freigeben in deinem Netz einmal erlauben. Klicke auf <b>Im Browser "
        "erlauben</b> und bestätige es dort; Dictate macht danach von selbst weiter.",
    "Allow in browser": "Im Browser erlauben",
    "Tailscale is switched off or signed out.": "Tailscale ist ausgeschaltet oder abgemeldet.",
    "The Dictate server runs, but it cannot be reached through Tailscale. Check that Tailscale is "
    "connected, then click <b>Check again</b>.":
        "Der Dictate-Server läuft, ist über Tailscale aber nicht erreichbar. Prüfe, ob Tailscale "
        "verbunden ist, und klicke dann auf <b>Erneut prüfen</b>.",
    "Tailscale did not share the Dictate server.": "Tailscale hat den Dictate-Server nicht freigegeben.",
    "The Dictate server did not start.": "Der Dictate-Server ist nicht gestartet.",
    "Name of the phone:": "Name des Handys:",
    "Phone": "Handy",
    "Scan this with the phone's camera\nto open {app} in the Play Store.":
        "Mit der Handykamera scannen,\num {app} im Play Store zu öffnen.",
    "Play Store": "Play Store",
    "Install the app <b>Tailscale</b> from the {play} and sign in with the <b>same account</b> as "
    "on this PC: <b>{account}</b>":
        "Installiere die App <b>Tailscale</b> aus dem {play} und melde dich mit <b>demselben Konto</b> "
        "an wie an diesem PC: <b>{account}</b>",
    "Link follows": "Link folgt",
    "Install the <b>Brepper Dictate</b> app: {link}": "Installiere die App <b>Brepper Dictate</b>: {link}",
    "Scan code": "Code scannen",
    "Open the Brepper Dictate app, tap <b>{scan}</b> and scan the code on the left.":
        "Öffne die App Brepper Dictate, tippe auf <b>{scan}</b> und scanne den Code links.",
    "Setup code for {name}": "Einrichtungscode für {name}",
    "Dictate could not make a code for the phone.": "Dictate konnte keinen Code für das Handy erstellen.",
    "Waiting for your phone …": "Warte auf dein Handy …",
    "{name} connected ✓": "{name} verbunden ✓",
    "Try it: on the phone open any app, tap into a text field and tap the Dictate bubble. Speak, "
    "and the text appears in the field.":
        "Probier es aus: Öffne auf dem Handy eine beliebige App, tippe in ein Textfeld und dann auf "
        "die Dictate-Blase. Sprich, und der Text erscheint im Feld.",
    "Connect another phone": "Weiteres Handy verbinden",
    "Connected phones": "Verbundene Handys",
    "No phones yet.": "Noch keine Handys.",
    "connected, last active {when}": "verbunden, zuletzt aktiv {when}",
    "not connected yet": "noch nicht verbunden",
    "Remove phone": "Handy entfernen",
    "Remove \"{name}\"? It can no longer dictate through this PC.":
        "„{name}“ entfernen? Es kann danach nicht mehr über diesen PC diktieren.",
    "Phone access is not working right now. Open \"Connect phone\" to see why.":
        "Der Handyzugang funktioniert gerade nicht. Öffne „Handy verbinden“, um zu sehen, warum.",
    # --- Connect phone: built-in network (phone_dialog.py, net_helper.py) -------
    "How should the phone reach this PC? Choose one:": "Wie soll das Handy diesen PC erreichen? Wähle eins:",
    "Tailscale app on this PC and the phone": "Tailscale-App auf diesem PC und dem Handy",
    "Tailscale account, without the app (sign in once in the browser)":
        "Tailscale-Konto, ohne App (einmal im Browser anmelden)",
    "Own server (Headscale), for example your own VPS": "Eigener Server (Headscale), zum Beispiel dein eigener VPS",
    "Network": "Netzwerk",
    "Switching …": "Wechsle …",
    "Dictate test network: server in Germany, no account": "Dictate-Testnetz: Server in Deutschland, ohne Konto",
    "https://net.example.com or a join code": "https://net.example.com oder ein Beitrittscode",
    "only for a Headscale without Dictate sign-up": "nur für einen Headscale ohne Dictate-Anmeldung",
    "Signing up at {server} …": "Anmeldung bei {server} …",
    "Too many sign-ups from this internet connection. Please try again in an hour.":
        "Zu viele Anmeldungen von diesem Internetanschluss. Bitte in einer Stunde noch einmal versuchen.",
    "This server has no sign-up without a key. Enter the key for this PC.":
        "Dieser Server bietet keine Anmeldung ohne Schlüssel. Gib den Schlüssel für diesen PC ein.",
    "This network is full at the moment.": "Dieses Netz ist im Moment voll.",
    "The server refused the sign-up.": "Der Server hat die Anmeldung abgelehnt.",
    "The server cannot be reached. Check the internet connection and try again.":
        "Der Server ist nicht erreichbar. Prüfe die Internetverbindung und versuche es noch einmal.",
    "Server or join code:": "Server oder Beitrittscode:",
    "Key for this PC:": "Schlüssel für diesen PC:",
    "Key for the phone:": "Schlüssel für das Handy:",
    "That code cannot be used here.": "Dieser Code passt hier nicht.",
    "Brepper Dictate connects this PC and your phone through its own private network, without the "
    "Tailscale app. Click Connect to start.":
        "Brepper Dictate verbindet diesen PC und dein Handy über ein eigenes privates Netz, ohne die "
        "Tailscale-App. Mit „Verbinden“ geht es los.",
    "Connect": "Verbinden",
    "Connecting to the network …": "Verbinde mit dem Netz …",
    "Starting the network …": "Starte das Netz …",
    "Enter the address of your server.": "Gib die Adresse deines Servers ein.",
    "That does not work yet: {why}": "Das geht so noch nicht: {why}",
    "Leave network": "Netz verlassen",
    "Remove this PC from the network? Phones can no longer reach it until you connect again.":
        "Diesen PC aus dem Netz entfernen? Handys erreichen ihn erst wieder, wenn du neu verbindest.",
    "Leaving the network …": "Verlasse das Netz …",
    "Connected: this PC is <b>{name}</b> in the network <b>{net}</b>.":
        "Verbunden: Dieser PC ist <b>{name}</b> im Netz <b>{net}</b>.",
    "Sign this PC in to Tailscale once: click <b>Sign in</b> and log in in the browser. Dictate "
    "continues by itself.":
        "Melde diesen PC einmal bei Tailscale an: Klicke auf <b>Anmelden</b> und melde dich im Browser "
        "an. Dictate macht danach von selbst weiter.",
    "Other network": "Anderes Netz",
    "The network did not accept the key. Create a new key on your Headscale server and enter it.":
        "Das Netz hat den Schlüssel nicht angenommen. Erzeuge auf deinem Headscale-Server einen neuen "
        "Schlüssel und trage ihn ein.",
    "The network part of Dictate is missing. Please install Dictate again.":
        "Der Netzwerkteil von Dictate fehlt. Bitte installiere Dictate neu.",
    "Dictate could not connect to the network. Check the internet connection and the server address.":
        "Dictate konnte sich nicht mit dem Netz verbinden. Prüfe die Internetverbindung und die "
        "Serveradresse.",
    "The app opens the Tailscale sign-in once: sign in with the <b>same account</b> as this PC "
    "({account}). The Tailscale app is not needed.":
        "Die App öffnet einmal die Tailscale-Anmeldung: Melde dich mit <b>demselben Konto</b> an wie an "
        "diesem PC ({account}). Die Tailscale-App brauchst du nicht.",
    "The phone joins your network by itself with the key in the code. The Tailscale app is not needed.":
        "Das Handy tritt deinem Netz mit dem Schlüssel aus dem Code von selbst bei. Die Tailscale-App "
        "brauchst du nicht.",
    "The code has no key for the phone: the app shows a registration link, which you confirm on your "
    "Headscale server. Easier: leave the network and connect again with a key for the phone.":
        "Der Code enthält keinen Schlüssel für das Handy: Die App zeigt einen Registrierungslink, den du "
        "auf deinem Headscale-Server bestätigst. Einfacher: Netz verlassen und mit einem Schlüssel für das "
        "Handy neu verbinden.",

    # --- Settings: five pages ------------------------------------------------
    "Save": "Speichern",
    "Cancel": "Abbrechen",
    "General": "Allgemein",
    "Circle": "Kreis",
    "Advanced": "Erweitert",
    "Dictation": "Diktieren",
    "Speech recognition": "Spracherkennung",
    "Jane Doe\nParakeet\nPost Gres -> PostgreSQL": "Erika Mustermann\nParakeet\nPost Gres -> PostgreSQL",
    "Names and terms": "Namen und Begriffe",
    "One per line (optional). Fixes words the recognizer spells by sound. "
    "\"Wrong -> Right\" replaces a word in every transcript.":
        "Einer pro Zeile (optional). Korrigiert Wörter, die die Erkennung nach Gehör schreibt. "
        "\"Falsch -> Richtig\" ersetzt ein Wort in jeder Erkennung.",
    "Nothing to set for this provider.": "Für diesen Anbieter gibt es hier nichts einzustellen.",
    "Updates": "Updates",
    "Settings most people never need to change.": "Einstellungen, die die meisten nie ändern müssen.",
    "Connection": "Verbindung",
    "What the bot gets": "Was der Bot bekommt",
    "Hold the hotkey and move the mouse towards a place of the circle (or tap an arrow key); "
    "let go to write there. Without a move the dictation is typed as spoken.":
        "Halte den Hotkey und bewege die Maus Richtung eines Platzes im Kreis (oder tippe eine "
        "Pfeiltaste); beim Loslassen wird dort geschrieben. Ohne Bewegung kommt das Diktat wörtlich.",
    "The modes need a language model: set one up under \"Written text\". Until then "
    "the circle shows only \"Ask your bot\", if a bot is set up.":
        "Die Modi brauchen ein Sprachmodell: Richte es unter \"Schrifttext\" ein. Bis dahin zeigt "
        "der Kreis nur \"Frag deinen Bot\", wenn ein Bot eingerichtet ist.",
    "Modes": "Modi",
    "One per line, \"Name = instructions for the model\". New modes appear "
    "above as entries for the circle; empty = no modes.":
        "Einer pro Zeile, \"Name = Anweisung an das Modell\". Neue Modi erscheinen oben als "
        "Einträge für den Kreis; leer = keine Modi.",
    "Written text through the modes of the circle": "Schrifttext über die Modi im Kreis",
    "A language model turns the dictation into tidy text, an email or a short "
    "message, depending on where you move in the circle. Without a mode the "
    "dictation is typed as spoken.":
        "Ein Sprachmodell macht aus dem Diktat sauberen Text, eine E-Mail oder eine Kurznachricht, "
        "je nachdem, wohin du im Kreis gehst. Ohne Modus wird das Diktat wörtlich eingefügt.",
    "Language model": "Sprachmodell",
    "Your style": "Dein Stil",

    # --- The example modes, shown in German; the model keeps the English ----
    "Translate the text into natural English.": "Übersetze den Text in natürliches Englisch.",
    "Write the dictation as a complete email in the language of the dictation (a German dictation: \"Betreff:\", \"Hallo\"; an English one: \"Subject:\", \"Hi\"): a subject line that names what the dictation is about in a few words of its own, a greeting, the body. The body contains every fact, name, date and number from the dictation and nothing else. When the dictation says who to write to (\"schreib dem Peter, dass ich morgen komme\"), that person is the recipient: greet them by name and write the message itself to them (\"Hallo Peter, ich komme morgen.\"). Use a placeholder in square brackets, like [Name], for anything else an email needs that was not said; the subject is never a placeholder. The email ends with the last sentence of the body: closing and signature are added later. {signature}":
        "Schreib das Diktat als vollständige E-Mail in der Sprache des Diktats (ein deutsches Diktat: \"Betreff:\", \"Hallo\"; ein englisches: \"Subject:\", \"Hi\"): eine Betreffzeile, die in wenigen eigenen Worten nennt, worum es im Diktat geht, eine Anrede, der Text. Der Text enthält jede Tatsache, jeden Namen, jedes Datum und jede Zahl aus dem Diktat und sonst nichts. Sagt das Diktat, an wen geschrieben wird (\"schreib dem Peter, dass ich morgen komme\"), ist diese Person der Empfänger: Sprich sie mit Namen an und schreib die Nachricht selbst an sie (\"Hallo Peter, ich komme morgen.\"). Was eine E-Mail sonst braucht, aber nicht gesagt wurde, steht als Platzhalter in eckigen Klammern, etwa [Name]; der Betreff ist nie ein Platzhalter. Die E-Mail endet mit dem letzten Satz des Textes: Grußformel und Signatur kommen später dazu. {signature}",
    "Write only the message the speaker wants to send, in the language of the dictation, in as few words as possible. Keep every fact, name, date, number and reason. Use short correct sentences; cut greetings, politeness and everything that repeats. Words like \"schreib dem Peter\" or \"sag der Anna\" name the recipient and stay out of the message, which speaks directly to that person. Examples: \"also ich wollte sagen dass ich heute leider später komme so gegen halb zehn weil die bahn ausgefallen ist\" -> \"Komme heute gegen halb zehn, die Bahn ist ausgefallen.\" | \"schreib dem jonas dass ich krank bin und er die präsentation am freitag übernehmen soll\" -> \"Ich bin krank. Übernimm bitte am Freitag die Präsentation.\" | \"sag der lena bitte ob sie mir bis montag die rechnung schicken kann\" -> \"Kannst du mir bis Montag die Rechnung schicken?\"":
        "Schreib nur die Nachricht, die der Sprecher verschicken will, in der Sprache des Diktats und mit so wenigen Wörtern wie möglich. Behalte jede Tatsache, jeden Namen, jedes Datum, jede Zahl und jeden Grund. Schreib kurze, korrekte Sätze; streich Grüße, Höflichkeiten und alles, was sich wiederholt. Wörter wie \"schreib dem Peter\" oder \"sag der Anna\" nennen den Empfänger und gehören nicht in die Nachricht, die diese Person direkt anspricht. Beispiele: \"also ich wollte sagen dass ich heute leider später komme so gegen halb zehn weil die bahn ausgefallen ist\" -> \"Komme heute gegen halb zehn, die Bahn ist ausgefallen.\" | \"schreib dem jonas dass ich krank bin und er die präsentation am freitag übernehmen soll\" -> \"Ich bin krank. Übernimm bitte am Freitag die Präsentation.\" | \"sag der lena bitte ob sie mir bis montag die rechnung schicken kann\" -> \"Kannst du mir bis Montag die Rechnung schicken?\"",

    # --- Guided set-up on first start ----------------------------------------
    "Brepper Dictate — Set up": "Brepper Dictate — Einrichtung",
    "Later": "Später",
    "Set up later": "Später einrichten",
    "Also use this model for written text (Email, English, Verbatim …)":
        "Dieses Modell auch für Schrifttext nutzen (E-Mail, Englisch, Wörtlich …)",
    "The modes of the circle then go to the same server as \"Ask your bot\";\n"
    "nothing has to be downloaded. Off: only \"Ask your bot\" uses it.\n"
    "Hermes is an agent: written text through it is slower than through a plain model server.":
        "Die Modi im Kreis gehen dann an denselben Server wie „Frag deinen Bot“;\n"
        "es muss nichts heruntergeladen werden. Aus: Nur „Frag deinen Bot“ nutzt ihn.\n"
        "Hermes ist ein Agent: Schrifttext über Hermes ist langsamer als über einen reinen Modell-Server.",
    "Back": "Zurück",
    "Next": "Weiter",
    "Finish": "Fertig",
    "Step {n} of {total} · {title}": "Schritt {n} von {total} · {title}",
    "Your key and speech recognition": "Deine Taste und die Spracherkennung",
    "Pick the key you hold while you speak. \"Local\" understands German offline on this "
    "computer: download the model once (about 640 MB) and nothing leaves the machine.":
        "Wähle die Taste, die du beim Sprechen hältst. \"Lokal\" versteht Deutsch offline auf diesem "
        "Rechner: Lade das Modell einmal herunter (etwa 640 MB), dann verlässt nichts den Rechner.",
    "Written text (optional)": "Schrifttext (optional)",
    "A language model turns the dictation into tidy text or an email. If one already runs "
    "here (Ollama, LM Studio, llama-server …), choose \"A server that is already running\", "
    "enter its address and test it. Otherwise just go on with Next; you can add it later.":
        "Ein Sprachmodell macht aus dem Diktat sauberen Text oder eine E-Mail. Läuft hier schon eins "
        "(Ollama, LM Studio, llama-server …), wähle \"Ein bereits laufender Server\", trag die Adresse "
        "ein und teste sie. Sonst einfach auf „Weiter“; das geht auch später.",
    "Your bot (optional)": "Dein Bot (optional)",
    "If you run your own assistant (Hermes, Open WebUI, Ollama …), enter its address and "
    "test it: \"Ask your bot\" then appears in the circle. Otherwise just go on with Next.":
        "Wenn du einen eigenen Assistenten betreibst (Hermes, Open WebUI, Ollama …), trag seine Adresse "
        "ein und teste sie: Dann erscheint \"Frag deinen Bot\" im Kreis. Sonst einfach auf „Weiter“.",
    "All set": "Alles bereit",
    "Hold the hotkey and speak; let go and the text appears where the cursor is. Move the "
    "mouse while holding to pick a place of the circle. Everything here can be changed "
    "later under Settings.":
        "Halte den Hotkey und sprich; beim Loslassen steht der Text dort, wo der Cursor ist. Bewegst du "
        "dabei die Maus, wählst du einen Platz im Kreis. Alles hier lässt sich später unter Einstellungen "
        "ändern.",

    # --- Answer window: follow-ups ------------------------------------------------
    "Follow-up question: type or dictate, Enter sends": "Folgefrage: tippen oder diktieren, Enter sendet",
    "Send": "Senden",
    "Step {n} · {step}": "Schritt {n} · {step}",
    "Drag to make the window bigger or smaller.": "Ziehen, um das Fenster größer oder kleiner zu machen.",

    # --- Devices: computers that use a workstation (phone_dialog.py, link_dialog.py, gui.py) ----
    "Workstation": "Arbeitsplatz",
    "This computer uses {name}: {parts}.": "Dieser Computer nutzt {name}: {parts}.",
    "Another PC with Dictate that is always on can do the work for this one: speech recognition, written text and the bot.":
        "Ein anderer PC mit Dictate, der immer läuft, kann die Arbeit für diesen übernehmen: Spracherkennung, "
        "Schrifttext und den Bot.",
    "Use a workstation…": "Arbeitsplatz verwenden…",
    "Use a workstation": "Arbeitsplatz verwenden",
    "Connect devices": "Geräte verbinden",
    "The workstation cannot be reached right now. Open Settings → Use a workstation to see why.":
        "Der Arbeitsplatz ist gerade nicht erreichbar. Unter Einstellungen → Arbeitsplatz verwenden steht, warum.",
    "Phone access is not working right now. Open \"Connect devices\" to see why.":
        "Der Gerätezugang funktioniert gerade nicht. Öffne „Geräte verbinden“, um zu sehen, warum.",
    "a workstation": "einen Arbeitsplatz",
    "the workstation": "dem Arbeitsplatz",
    "nothing": "nichts",
    "speech recognition": "Spracherkennung",
    "written text": "Schrifttext",
    "bot": "Bot",
    "Set up a device": "Gerät einrichten",
    "net.brepper.com: free test service, no account": "net.brepper.com: kostenloser Testdienst, ohne Konto",
    "net.brepper.com is a free test service without any guarantee: it may be slow, fail or be switched off at any time, and nobody is responsible for it working. For lasting use choose a Tailscale account or your own server. Audio and text stay encrypted end to end; the service only introduces the devices.":
        "net.brepper.com ist ein kostenloser Testdienst ohne jede Gewähr: Er kann langsam sein, ausfallen oder "
        "jederzeit abgeschaltet werden, und niemand ist dafür verantwortlich, dass er funktioniert. Für den "
        "dauerhaften Einsatz nimm ein Tailscale-Konto oder deinen eigenen Server. Ton und Text bleiben Ende zu "
        "Ende verschlüsselt; der Dienst macht die Geräte nur miteinander bekannt.",
    "Computer": "Computer",
    "Whoever has this code can use this PC's Dictate: send it only to yourself.":
        "Wer diesen Code hat, kann das Dictate dieses PCs nutzen: Schick ihn nur an dich selbst.",
    "Copy code": "Code kopieren",
    "Connect another device": "Weiteres Gerät verbinden",
    "Install <b>Brepper Dictate</b> on the other computer: {link}":
        "Installiere <b>Brepper Dictate</b> auf dem anderen Computer: {link}",
    "There open Settings → General → <b>Use a workstation</b> and paste this code (the set-up on first start offers it too).":
        "Öffne dort Einstellungen → Allgemein → <b>Arbeitsplatz verwenden</b> und füge diesen Code ein (die "
        "Einrichtung beim ersten Start bietet das auch an).",
    "Connected devices": "Verbundene Geräte",
    "Remove device": "Gerät entfernen",
    "Device:": "Gerät:",
    "Name of the computer:": "Name des Computers:",
    "The other computer needs the <b>Tailscale</b> app, signed in with the <b>same account</b> as this PC: <b>{account}</b>":
        "Der andere Computer braucht die <b>Tailscale</b>-App, angemeldet mit <b>demselben Konto</b> wie dieser "
        "PC: <b>{account}</b>",
    "Waiting for your computer …": "Warte auf deinen Computer …",
    "No devices yet.": "Noch keine Geräte.",
    "The other computer signs in to Tailscale once in the browser, with the <b>same account</b> as this PC. It does not need the Tailscale app.":
        "Der andere Computer meldet sich einmal im Browser bei Tailscale an, mit <b>demselben Konto</b> wie dieser "
        "PC. Die Tailscale-App braucht er nicht.",
    "The other computer joins your network by itself with the code. It does not need the Tailscale app.":
        "Der andere Computer tritt deinem Netz mit dem Code von selbst bei. Die Tailscale-App braucht er nicht.",
    "Try it: on the other computer hold the hotkey and speak; it now uses this PC.":
        "Probier es aus: Halte am anderen Computer den Hotkey und sprich; er nutzt jetzt diesen PC.",
    "Something went wrong.": "Etwas ist schiefgegangen.",
    "A workstation is a PC with Dictate that is always on. This computer can use its speech recognition, its written text and its bot, so it needs no models of its own.":
        "Ein Arbeitsplatz ist ein PC mit Dictate, der immer läuft. Dieser Computer kann dessen Spracherkennung, "
        "Schrifttext und Bot mitbenutzen und braucht dann keine eigenen Modelle.",
    "Code from the workstation": "Code vom Arbeitsplatz",
    "On the workstation: Connect devices → Computer → Copy code. Paste it here.":
        "Am Arbeitsplatz: Geräte verbinden → Computer → Code kopieren. Hier einfügen.",
    "What this computer uses": "Was dieser Computer mitbenutzt",
    "Speech recognition on the workstation": "Spracherkennung auf dem Arbeitsplatz",
    "Written text with the workstation's language model": "Schrifttext mit dem Sprachmodell des Arbeitsplatzes",
    "\"Ask your bot\" with the workstation's bot": "„Frag deinen Bot“ mit dem Bot des Arbeitsplatzes",
    "Stop using it": "Nicht mehr verwenden",
    "Apply": "Übernehmen",
    "Connecting to {name} …": "Verbinde mit {name} …",
    "Connected with <b>{name}</b>. There this computer is called \"{who}\".":
        "Verbunden mit <b>{name}</b>. Dort heißt dieser Computer „{who}“.",
    "Stop using the workstation? Speech recognition, written text and the bot go back to this computer's own settings.":
        "Den Arbeitsplatz nicht mehr verwenden? Spracherkennung, Schrifttext und Bot gehen zurück auf die "
        "eigenen Einstellungen dieses Computers.",
    "That is not a code from \"Connect devices\". Copy the whole code, it starts with dictate://":
        "Das ist kein Code aus „Geräte verbinden“. Kopiere den ganzen Code, er beginnt mit dictate://",
    "Dictate's network part is missing in this installation. Install Brepper Dictate again.":
        "In dieser Installation fehlt der Netzwerkteil von Dictate. Installiere Brepper Dictate neu.",
    "This computer could not join the workstation's network.":
        "Dieser Computer konnte dem Netz des Arbeitsplatzes nicht beitreten.",
    "Something answered in the workstation's place, so nothing was sent. Make a new code on the workstation.":
        "Statt des Arbeitsplatzes hat etwas anderes geantwortet, deshalb wurde nichts gesendet. Erstelle am "
        "Arbeitsplatz einen neuen Code.",
    "The workstation does not answer. Is it on, with \"Connect devices\" switched on?":
        "Der Arbeitsplatz antwortet nicht. Ist er an und „Geräte verbinden“ eingeschaltet?",
    "The workstation does not know this code (removed there?). Make a new one.":
        "Der Arbeitsplatz kennt diesen Code nicht (dort entfernt?). Erstelle einen neuen.",
    "The workstation runs an older Dictate. Update it there first.":
        "Auf dem Arbeitsplatz läuft ein älteres Dictate. Aktualisiere es dort zuerst.",
    "Sign in once in the browser, with the same account as the workstation.":
        "Melde dich einmal im Browser an, mit demselben Konto wie am Arbeitsplatz.",
    "Paste the code the workstation shows for a computer.":
        "Füge den Code ein, den der Arbeitsplatz für einen Computer anzeigt.",
    "Written text is switched off on the workstation.": "Auf dem Arbeitsplatz ist Schrifttext ausgeschaltet.",
    "Ticked parts run on the workstation; the others on this computer.":
        "Angehakte Teile laufen auf dem Arbeitsplatz, die anderen auf diesem Computer.",
    "The server lists models but does not answer a request: {err}":
        "Der Server listet Modelle, beantwortet aber keine Anfrage: {err}",
    # A star on GitHub, asked once (star_ask.py)
    "You have dictated more than {words} words with Brepper. Brepper is free and open source; if you like it, a star on GitHub helps others find it.":
        "Du hast mit Brepper schon mehr als {words} Wörter diktiert. Brepper ist kostenlos und Open Source; wenn es dir gefällt, hilft ein Stern auf GitHub anderen, es zu finden.",
    "Enjoying Brepper? A star on GitHub helps others find it. See the main window.":
        "Gefällt dir Brepper? Ein Stern auf GitHub hilft anderen, es zu finden. Mehr im Hauptfenster.",
    "Star on GitHub": "Stern auf GitHub geben",
    "No thanks": "Nein danke",
}
