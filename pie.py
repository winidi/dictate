"""Pie menu: pick a mode for this dictation while the hotkey is held.

Hold the hotkey, move the mouse a little in a direction (or tap an arrow
key), release: the segment the pointer points into is the mode — "English",
"Email", whatever is configured. No movement means Standard: the
text as spoken, on one line. Only the direction counts, so the pointer may leave the circle.

The selection never depends on the picture. GestureTracker works from raw
pointer motion on every platform (absolute positions from pynput, relative
counts from evdev on Wayland). PieOverlay is the feedback where a window
can be drawn at the pointer without taking focus (Windows, X11); on GNOME
Wayland the shell's own OSD shows the current mode instead.

Where the circle is drawn, a click on one of its places picks that mode
for good and folds the circle into a small pill (PillOverlay): the pointer
is then free to switch windows, and the release takes the picked mode.
Resting the pointer on the pill opens the circle again.
"""
import math
import os
import shutil
import subprocess
import sys
import threading

from PyQt6.QtCore import QEasingCurve, Qt, QPoint, QPointF, QRectF, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget

import bot
import core
from i18n import tr

DEAD_ZONE = 60   # pointer must move this far (px / mouse counts) before a segment counts
RING = 170       # radius of the drawn circle
LABEL_RADIUS = (DEAD_ZONE + RING) / 2   # labels sit between the centre and the rim
# A place can open arcs outside the circle (Kando's idea), one ring after
# the other: "Ask your bot" offers Local or Claude, then Claude's model,
# then how long to think. Past SUB_ZONE the direction picks a piece of the
# first arc, each ring further out one of the next. Every ring spans the
# whole place, so its pieces stay as wide as the first ring's.
SUB_ZONE = RING                  # pointer distance where the outer arcs take over
ARC_W, ARC_GAP = 64, 6           # width of one ring of arcs, and the gap before it
ARC_IN, ARC_OUT = RING + 8, RING + 8 + ARC_W    # the first ring
MAX_LEVELS = 3


def arc_ring(level):
    """Inner and outer radius of the ring of arcs at level (0 = first)."""
    inner = ARC_IN + level * (ARC_W + ARC_GAP)
    return inner, inner + ARC_W


def arc_span(n) -> float:
    """Degrees the rings of arcs of one place span. A place of six or eight
    is narrow; its arcs still get a quarter of the circle, centred on it, so
    "Thorough" and "Sonnet" keep room."""
    return max(360.0 / n, 90.0) if n > 0 else 0.0


def label_width(n, r, wide, narrow) -> float:
    """Room for a place's name at radius r: what the place leaves between its
    neighbours, at most wide (top and bottom) or narrow (left and right)."""
    return min(wide if narrow is None else narrow, 2 * r * math.sin(math.pi / n) - 6) if n > 2 else wide


def chosen_pieces(entry, path) -> list:
    """The pieces a path picked on the rings of entry's arcs, first ring first."""
    out, nodes = [], list((entry or {}).get("children") or [])
    for i in path or []:
        if not 0 <= i < len(nodes):
            break
        out.append(nodes[i])
        nodes = list(nodes[i].get("children") or [])
    return out


def level_at(d):
    """The ring of arcs at pointer distance d, or None inside the circle."""
    if d < SUB_ZONE:
        return None
    return int((d - SUB_ZONE) // (ARC_W + ARC_GAP))


def pieces_along(tree, path):
    """The pieces of each ring a path through tree shows: the first ring,
    then the children of each chosen piece that has some."""
    rings, nodes = [], list(tree or [])
    for i in range(MAX_LEVELS):
        if not nodes:
            break
        rings.append(nodes)
        if i >= len(path) or path[i] >= len(nodes):
            break
        nodes = list(nodes[path[i]].get("children") or [])
    return rings

# Clockwise from 12 o'clock; each arrow key picks the segment nearest its direction.
DEFAULT_MODES = [
    {"name": "English",   "instructions": "Translate the text into natural English."},
    {"name": "Email",     "instructions": "Write the dictation as a complete email in the language of the dictation (a German dictation: \"Betreff:\", \"Hallo\"; an English one: \"Subject:\", \"Hi\"): a subject line that names what the dictation is about in a few words of its own, a greeting, the body. The body contains every fact, name, date and number from the dictation and nothing else. When the dictation says who to write to (\"schreib dem Peter, dass ich morgen komme\"), that person is the recipient: greet them by name and write the message itself to them (\"Hallo Peter, ich komme morgen.\"). Use a placeholder in square brackets, like [Name], for anything else an email needs that was not said; the subject is never a placeholder. The email ends with the last sentence of the body: closing and signature are added later. {signature}"},
    {"name": "Short message", "instructions": "Write only the message the speaker wants to send, in the language of the dictation, in as few words as possible. Keep every fact, name, date, number and reason. Use short correct sentences; cut greetings, politeness and everything that repeats. Words like \"schreib dem Peter\" or \"sag der Anna\" name the recipient and stay out of the message, which speaks directly to that person. Examples: \"also ich wollte sagen dass ich heute leider später komme so gegen halb zehn weil die bahn ausgefallen ist\" -> \"Komme heute gegen halb zehn, die Bahn ist ausgefallen.\" | \"schreib dem jonas dass ich krank bin und er die präsentation am freitag übernehmen soll\" -> \"Ich bin krank. Übernimm bitte am Freitag die Präsentation.\" | \"sag der lena bitte ob sie mir bis montag die rechnung schicken kann\" -> \"Kannst du mir bis Montag die Rechnung schicken?\""},
]

# Earlier wordings of the examples, as a list saved back then still holds them;
# today's wording takes their place (the first Email one let the model write
# "Betreff: [Betreff]").
RETIRED_INSTRUCTIONS = {
    "Write the dictation as a complete email, everything in the language of the dictation (in German: \"Betreff:\", \"Hallo\"): a subject line, a greeting, the body. The body contains every fact, name, date and number from the dictation and nothing else. When the dictation says who to write to (\"schreib dem Peter, dass ich morgen komme\"), that person is the recipient: greet them by name and write the message itself to them (\"Hallo Peter, ich komme morgen.\"). Use a placeholder in square brackets, like [Name], for anything an email needs that was not said. The email ends with the last sentence of the body: closing and signature are added later. {signature}":
        DEFAULT_MODES[1]["instructions"],
}


def current_instructions(text):
    """A mode's instructions in today's wording."""
    return RETIRED_INSTRUCTIONS.get(text, text)


def modes_for(cfg):
    """Configured modes, or the examples when nothing was ever saved."""
    m = cfg.get("polish_modes")
    if m is None:
        m = [{**x, "name": tr(x["name"])} for x in DEFAULT_MODES]
    return [{**x, "instructions": current_instructions(x.get("instructions", ""))}
            for x in m if (x.get("name") or "").strip()]


def draw_label(p, box, text):
    """A name in a place of the circle: on one line if it fits, else on two
    lines split at the middle space, else in a smaller font (not below 7 pt),
    elided only as a last resort."""
    font = QFont(p.font())
    fm = QFontMetrics(font)
    lines = [text]
    if fm.horizontalAdvance(text) > box.width() and " " in text:
        cut = min((i for i, ch in enumerate(text) if ch == " "), key=lambda i: abs(i - len(text) / 2))
        lines = [text[:cut], text[cut + 1:]]
    # The circle's font is set in pixels (pointSizeF() is then -1): shrink in those.
    pixels = font.pixelSize() > 0
    size = font.pixelSize() if pixels else font.pointSizeF()
    floor = 10 if pixels else 7
    while size > floor and max(QFontMetrics(font).horizontalAdvance(t) for t in lines) > box.width():
        size -= 1 if pixels else 0.5
        font.setPixelSize(int(size)) if pixels else font.setPointSizeF(size)
    p.setFont(font)
    fm = QFontMetrics(font)
    p.drawText(box, Qt.AlignmentFlag.AlignCenter,
               "\n".join(fm.elidedText(t, Qt.TextElideMode.ElideRight, int(box.width())) for t in lines))


# --- what sits where on the circle ----------------------------------------------
# The places are filled from a list of entries: the configured modes, "written
# text" (the model tidies the sentence as it was spoken) and a few
# translations. The centre is always "as spoken" (no model at all).
# cfg["pie_slots"] holds the ids, the first at 12 o'clock, clockwise; None =
# the default: written text at the bottom, the modes around it.
SLOTS = 4        # places on a circle nobody changed; Settings > Circle offers 4, 6 or 8
COUNTS = (4, 6, 8)
BOTTOM = 2       # the place at 6 o'clock (of four)
CLEAN_ID = "builtin:clean"
ASK_ID = "builtin:ask"       # Ask your bot: the agents set up (bot.py, claude_code.py, pi_agent.py)
# Earlier "Ask Claude" and "Ask Pi" had places of their own; a circle saved
# back then gets "Ask your bot" there instead (slot_ids).
ASK_CLAUDE_ID = "builtin:ask_claude"
ASK_PI_ID = "builtin:ask_pi"
# With six or eight places and pictures on, "Ask your bot" takes two places
# side by side: the upper one sends the picture, this one does not.
ASK_NOPIC_ID = "builtin:ask_nopic"
ASK_IDS = (ASK_ID, ASK_NOPIC_ID, ASK_CLAUDE_ID, ASK_PI_ID)


def place_count(cfg) -> int:
    n = cfg.get("pie_count")
    return n if n in COUNTS else SLOTS


def two_ask_places(cfg) -> bool:
    """ "Ask your bot" with and without the picture on places of their own."""
    return place_count(cfg) >= 6 and bool(cfg.get("bot_send_screenshot"))


def ask_places(n) -> tuple:
    """Where "Ask your bot" goes by default: the place on the left, and the
    one below it for "without picture" (n places)."""
    return {4: (3, 2), 6: (5, 4), 8: (6, 5)}.get(n, (3, 2))
LEFT = 3                     # the place at 9 o'clock
LANGUAGES = [("es", "Spanish"), ("fr", "French"), ("it", "Italian"), ("tr", "Turkish"), ("pl", "Polish")]


def mode_id(name):
    return "mode:" + name


def catalog(cfg, modes=None):
    """Everything that can be put on the circle, as dicts with id, name and
    instructions."""
    out, seen = [], set()
    for m in (modes_for(cfg) if modes is None else modes):
        name = (m.get("name") or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(mode_entry(cfg, m, name))
    out.append({"id": CLEAN_ID, "name": tr("Written text"), "instructions": ""})
    out.extend(ask_entries(cfg))
    for code, english in LANGUAGES:
        out.append({"id": "builtin:lang:" + code, "name": tr(english),
                    "instructions": f"Translate the text into natural {english}."})
    return out


# Where a mode's words go: "" the written-text model (as ever), an agent
# ("bot", "claude", "pi"), or "choose": the agent is picked on the circle's
# arcs, as with "Ask your bot". What comes back: OUT_WINDOW the answer
# window (Insert, follow-ups), OUT_TYPE typed where the cursor is.
TARGETS = ("", "bot", "claude", "pi", "choose")
OUT_WINDOW, OUT_TYPE = "window", "type"


def is_agent_mode(entry) -> bool:
    """A mode whose words go to an agent, not to the written-text model."""
    return (entry or {}).get("target") in ("bot", "claude", "pi", "choose")


def mode_entry(cfg, m, name) -> dict:
    """A mode as an entry of the circle. One for an agent carries the agent
    (backend) or, for "choose", the arcs to pick it; while that agent is not
    set up it waits ("setup") and its place stays empty when dictating."""
    entry = {"id": mode_id(name), "name": name, "instructions": m.get("instructions", "")}
    target = m.get("target") or ""
    if target not in TARGETS or not target:
        return entry
    entry.update(target=target, output=OUT_TYPE if m.get("output") == OUT_TYPE else OUT_WINDOW)
    found = agents(cfg)
    if target == "choose":
        backend, children = agent_tree(found)
        if not found:
            entry["setup"] = True
        elif backend:
            entry.update(backend=backend, children=children)
        else:
            entry["children"] = children
    elif target not in [b.split(":", 1)[1] for b, _, _ in found]:
        entry["setup"] = True
    else:
        entry["backend"] = target
    return entry


def agent_tree(found) -> tuple:
    """(backend, arcs) for agents found: one agent gives its own arcs and
    its name, several give a first arc that picks the agent."""
    if len(found) == 1:
        backend, _, arcs = found[0]
        return backend.split(":", 1)[1], arcs()
    return "", [{"id": backend, "name": label, "children": arcs()} for backend, label, arcs in found]


def agents(cfg) -> list:
    """The agents "Ask your bot" can ask, as (backend id, label, arcs):
    the bot service set up (Hermes, Ollama …), Claude Code, Pi."""
    import claude_code
    import pi_agent
    out = []
    if bot.configured(cfg):
        import terminal
        out.append((BACKEND_BOT, tr("Local") if terminal.is_here(cfg.get("bot_url")) else tr("Server"), bot_arcs))
    if claude_code.enabled(cfg):
        out.append((BACKEND_CLAUDE, "Claude", claude_arcs))
    if pi_agent.enabled(cfg):
        out.append((BACKEND_PI, "Pi", pi_arcs))
    return out


def ask_entry(cfg) -> dict:
    """ "Ask your bot", on every system the same: with one agent its arcs
    follow at once, with more the first arc picks the agent. Without any
    agent it is still offered for the circle ("setup"), so it can be placed;
    it then waits for an agent under Settings > Bot."""
    found = agents(cfg)
    ask = {"id": ASK_ID, "name": tr("Ask your bot"), "instructions": ""}
    if not found:
        return dict(ask, setup=True)
    backend, children = agent_tree(found)
    ask["children"] = children
    if backend:
        ask["backend"] = backend
    if cfg.get("bot_send_screenshot") and not two_ask_places(cfg):
        # Two halves: the upper one sends the picture of the window, the
        # lower one does not ("put X on my list" needs no picture).
        ask["halves"] = {"picture": tr("With picture"), "none": tr("Without picture")}
    return ask


def ask_entries(cfg) -> list:
    """ "Ask your bot" for the circle; with six or eight places and pictures
    on, as two entries: with the picture and without."""
    ask = ask_entry(cfg)
    if not two_ask_places(cfg):
        return [ask]
    return [dict(ask, name=tr("Ask with picture"), picture=True, camera="on"),
            dict(ask, id=ASK_NOPIC_ID, name=tr("Ask without picture"), picture=False, camera="off")]


def default_slots(cfg, modes=None):
    """Written text sits at the bottom, the modes fill the other places in
    their order. With a bot or another agent set up, "Ask your bot" takes the
    place on the left (and the one below it for "without picture" when it
    has two). Four places: with four or more modes the third one gives up
    its place, as ever."""
    n = place_count(cfg)
    bottom = n // 2
    ids = [""] * n
    ids[bottom] = CLEAN_ID
    if agents(cfg):
        ask, nopic = ask_places(n)
        ids[ask] = ASK_ID
        if two_ask_places(cfg):
            ids[nopic] = ASK_NOPIC_ID
    modes_ = [c["id"] for c in catalog(cfg, modes) if c["id"].startswith("mode:")]
    if n == SLOTS:
        # Four places as ever: the first two modes on top and right, on the
        # left the third (the fourth, when there are four or more), unless
        # "Ask your bot" sits there.
        modes_ = modes_[:2] + (modes_[3:4] if len(modes_) >= SLOTS else modes_[2:3])
        order = [0, 1, 3]
    else:
        order = list(range(n))
    for i, mode in zip([i for i in order if not ids[i]], modes_):
        ids[i] = mode
    return ids


def slot_ids(cfg, modes=None):
    saved = cfg.get("pie_slots")
    if isinstance(saved, list) and len(saved) >= SLOTS and any(saved):
        ids = fit_slots([str(x or "") for x in saved], place_count(cfg))
        for old in (ASK_CLAUDE_ID, ASK_PI_ID):      # one "Ask your bot" for every agent now
            if old in ids:
                ids[ids.index(old)] = "" if ASK_ID in ids else ASK_ID
        if not two_ask_places(cfg) and ASK_NOPIC_ID in ids:
            ids[ids.index(ASK_NOPIC_ID)] = ""         # "without picture" is a half of "Ask your bot" again
        return ids
    return default_slots(cfg, modes)


def fit_slots(ids, n) -> list:
    """The places for a circle of n: more places are empty; with fewer, what
    sat on a place that goes moves to an empty place that stays, if any."""
    ids = list(ids)
    if len(ids) <= n:
        return ids + [""] * (n - len(ids))
    kept, gone = ids[:n], [x for x in ids[n:] if x]
    for x in gone:
        if "" in kept:
            kept[kept.index("")] = x
    return kept


def ring(cfg):
    """The places of the circle as entries; None where nothing sits, and
    where "Ask your bot" waits for an agent to be set up."""
    by_id = {c["id"]: c for c in catalog(cfg)}
    return [None if (by_id.get(i) or {}).get("setup") else by_id.get(i) for i in slot_ids(cfg)]


# The pieces of "Ask your bot"'s first arc when it is split between the two.
BACKEND_BOT = "backend:bot"
BACKEND_CLAUDE = "backend:claude"
BACKEND_PI = "backend:pi"
# Claude Code's models (its aliases for the latest of each) and how long it
# thinks (its --effort).
CLAUDE_MODELS = [("fable", "Fable"), ("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku")]
CLAUDE_EFFORTS = [("low", "Short"), ("medium", "Normal"), ("high", "Thorough"), ("max", "Maximum")]


def bot_arcs():
    """The bot's arc: how long it thinks."""
    return [{"id": level, "name": tr(label)} for level, label in bot.REASONING_CHOICES]


PI_THINKING = [("none", "Off"), ("low", "Short"), ("medium", "Normal"), ("high", "Thorough")]


def pi_arcs():
    """Pi's arc: how long it thinks (the model is Pi's own setting)."""
    return [{"id": "effort:" + level, "name": tr(label)} for level, label in PI_THINKING]


def claude_arcs():
    """Claude's arcs: the model, then how long it thinks."""
    efforts = [{"id": "effort:" + e, "name": tr(label)} for e, label in CLAUDE_EFFORTS]
    return [{"id": "model:" + m, "name": name, "children": efforts} for m, name in CLAUDE_MODELS]


def backend_of(mode) -> tuple:
    """(backend, reasoning, model) of a chosen "Ask" entry: "bot", "claude"
    or "pi", the thinking level and Claude's model its arcs chose ("" for
    the setting's)."""
    mode = mode or {}
    backend = mode.get("backend") or {ASK_CLAUDE_ID: "claude", ASK_PI_ID: "pi"}.get(mode.get("id"), "bot")
    reasoning = model = ""
    for choice in mode.get("choices") or ([mode["choice"]] if mode.get("choice") else []):
        if choice in (BACKEND_BOT, BACKEND_CLAUDE, BACKEND_PI):
            backend = choice.split(":", 1)[1]
        elif choice.startswith("model:"):
            model = choice[6:]
        elif choice.startswith("effort:"):
            reasoning = choice[7:]
        else:
            reasoning = choice
    return backend, reasoning, model


def drop(slots, item_id, target):
    """item_id dropped on place target. An entry sits on the circle once: when
    it already has a place, the two places swap. "" empties the place."""
    out = list(slots)
    if not 0 <= target < len(out):
        return out
    if item_id and item_id in out and out.index(item_id) != target:
        out[out.index(item_id)] = out[target]
    out[target] = item_id
    return out


def segment_for(dx, dy, n):
    """Index of the segment the vector (dx right, dy down) points into, or
    None inside the dead zone. Segment 0 is centred at 12 o'clock, the rest
    follow clockwise."""
    if n <= 0 or math.hypot(dx, dy) < DEAD_ZONE:
        return None
    ang = math.degrees(math.atan2(dx, -dy)) % 360     # 0 = up, 90 = right
    step = 360.0 / n
    return int(((ang + step / 2) % 360) // step)


_ARROW_ANGLES = {"up": 0, "right": 90, "down": 180, "left": 270}


def sub_for(dx, dy, n, segment, k):
    """Which of the k pieces of segment's outer arc the vector points into,
    or None before SUB_ZONE. The pieces split the segment's angle clockwise."""
    if segment is None or k <= 0 or n <= 0 or math.hypot(dx, dy) < SUB_ZONE:
        return None
    step, span = 360.0 / n, arc_span(n)
    ang = math.degrees(math.atan2(dx, -dy)) % 360
    start = (segment * step - span / 2) % 360
    off = (ang - start) % 360
    if off >= span:
        return None
    return min(int(off // (span / k)), k - 1)


def within_arcs(dx, dy, n, segment) -> bool:
    """Out past the circle, inside the span of segment's arcs."""
    if segment is None or n <= 0 or math.hypot(dx, dy) < SUB_ZONE:
        return False
    step, span = 360.0 / n, arc_span(n)
    ang = math.degrees(math.atan2(dx, -dy)) % 360
    return (ang - (segment * step - span / 2)) % 360 < span


def half_for(dx, dy, n, segment):
    """0 or 1: the first or second half (clockwise) of segment the vector
    points into; None in the dead zone or outside the segment's angle."""
    if segment is None or n <= 0 or math.hypot(dx, dy) < DEAD_ZONE:
        return None
    step = 360.0 / n
    ang = math.degrees(math.atan2(dx, -dy)) % 360
    off = (ang - (segment * step - step / 2)) % 360
    if off >= step:
        return None
    return 0 if off < step / 2 else 1


def windows_text(n: int) -> str:
    """How many windows the question carries, for the circle and the pill."""
    return tr("1 window") if n == 1 else tr("{n} windows", n=n)


def upper_half(segment, n):
    """The half of segment (0 or 1, clockwise) that sits higher on the
    screen, the left one when both are level. "Ask your bot" sends the
    picture from there."""
    step = 360.0 / n
    mids = [math.radians(segment * step - step / 4), math.radians(segment * step + step / 4)]
    return min((0, 1), key=lambda h: (-round(math.cos(mids[h]), 6), round(math.sin(mids[h]), 6)))


def draw_camera(p, centre, color, crossed=False):
    """A small camera; struck through for "no picture"."""
    x, y = centre.x(), centre.y()
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(color, 2))
    p.drawRoundedRect(QRectF(x - 10, y - 6, 20, 14), 3, 3)
    p.drawRect(QRectF(x - 4, y - 9, 8, 3))
    p.drawEllipse(QPointF(x, y + 1), 4, 4)
    if crossed:
        p.drawLine(QPointF(x - 12, y + 10), QPointF(x + 12, y - 10))
    p.restore()


def segment_for_arrow(name, n):
    """The segment an arrow key stands for: the one whose centre is nearest."""
    if n <= 0:
        return None
    step = 360.0 / n
    return int(((_ARROW_ANGLES[name] + step / 2) % 360) // step)


def use_overlay():
    """Can a window be drawn at the pointer without touching focus? Not on
    Wayland, where the compositor places windows and hands out focus."""
    return not (core.IS_LINUX and os.environ.get("XDG_SESSION_TYPE") == "wayland")


def follows_pointer():
    """Does the circle sit on the real pointer: centred on it (the pointer
    moved to the centre when the circle had to move in from the edge of the
    screen), and on Linux tracking its real position instead of evdev's mouse
    counts? Wherever the circle is drawn."""
    return use_overlay()


class GestureTracker:
    """Pointer motion since the hotkey went down, reduced to a segment.
    Called from listener threads; cheap. on_change(segment) fires only when
    the segment changes."""

    def __init__(self, on_change):
        self._lock = threading.Lock()
        self._on_change = on_change
        self.active = False
        self.n = 0
        self.dx = self.dy = 0.0
        self._origin = None
        self.segment = None
        self.path = []             # the piece chosen on each ring of arcs, from the first out
        self._subs = {}            # segment -> its arcs (a tree of pieces)
        self.half = None           # half of the segment (0/1 clockwise) where it is split
        self._halves = set()       # segments split in two halves
        self._scale = 1.0          # listener units per pixel of the circle
        self._absolute = False     # only the pointer's real position counts, no mouse counts

    def start(self, n, origin=None, subs=None, halves=(), scale=1.0, absolute=False):
        """origin and the positions abs_move gets are in the listener's
        units (pointer_origin); scale of those make one pixel."""
        with self._lock:
            self.active = True
            self.n = n
            self.dx = self.dy = 0.0
            self._origin = origin
            self._scale = scale or 1.0
            self._absolute = absolute
            self.segment = None
            self.path = []
            # A number stands for that many pieces without rings after them.
            self._subs = {k: ([{}] * v if isinstance(v, int) else list(v)) for k, v in (subs or {}).items()}
            self.half = None
            self._halves = set(halves)

    def stop(self):
        with self._lock:
            self.active = False
            return self.segment

    def abs_move(self, x, y):
        with self._lock:
            if not self.active:
                return
            if self._origin is None:
                self._origin = (x, y)
                return
            self.dx = (x - self._origin[0]) / self._scale
            self.dy = (y - self._origin[1]) / self._scale
            self._update()

    def rel_move(self, ddx, ddy):
        """Raw mouse counts (evdev): no pointer acceleration, so they drift
        from where the pointer really is. Ignored when the real position
        comes in (absolute)."""
        with self._lock:
            if not self.active or self._absolute:
                return
            self.dx += ddx
            self.dy += ddy
            self._update()

    def set_segment(self, segment):
        """From an arrow key: jump straight to a segment (None = centre)."""
        with self._lock:
            if not self.active:
                return
            self.dx = self.dy = 0.0
            if segment != self.segment or self.path or self.half is not None:
                self.segment = segment
                self.path = []
                self.half = None
                self._on_change(segment)

    @property
    def sub(self):
        """The piece of the first arc, or None."""
        return self.path[0] if self.path else None

    def vector(self):
        return self.dx, self.dy

    def _path(self, seg):
        """The pieces chosen on the rings of arcs. Each ring keeps the piece
        the pointer left it through; going back in lets go of the rings
        further out, so the way out can be taken again."""
        tree = self._subs.get(seg)
        level = level_at(math.hypot(self.dx, self.dy))
        if not tree or level is None:
            return []
        path = list(self.path) if seg == self.segment else []
        rings = pieces_along(tree, path)
        level = min(level, len(rings) - 1)
        if level > len(path):
            level = len(path)            # a ring is only open once the one before it has a piece
        piece = sub_for(self.dx, self.dy, self.n, seg, len(rings[level]))
        if piece is None:
            return path[:level + 1]
        return path[:level] + [piece]

    def _update(self):
        seg = segment_for(self.dx, self.dy, self.n)
        if self.segment in self._subs and within_arcs(self.dx, self.dy, self.n, self.segment):
            seg = self.segment            # out on its arcs, which may be wider than the place
        path = self._path(seg)
        half = None
        if seg in self._halves:
            # Out on the arc the half stays the one the pointer left through,
            # so every piece of the arc can be reached from either half.
            half = self.half if seg == self.segment else None
            if half is None or math.hypot(self.dx, self.dy) < SUB_ZONE:
                half = half_for(self.dx, self.dy, self.n, seg)
        if seg != self.segment or path != self.path or half != self.half:
            self.segment = seg
            self.path = path
            self.half = half
            self._on_change(seg)


def ring_outer(modes, segment, path=()):
    """How far out the circle reaches in segment's direction: its rim, or
    the last ring of arcs it shows there ("Ask your bot")."""
    if not modes:
        return DEAD_ZONE                 # the centre alone
    rings = pieces_along(modes[segment].get("children"), path) if (
        segment is not None and segment < len(modes)) else []
    return arc_ring(len(rings) - 1)[1] if rings else RING


def pointer_origin(pos):
    """The pointer's position in the units the mouse listener reports, and
    how many of those make one pixel of the circle.

    On Windows pynput reports physical pixels (Qt makes the process DPI
    aware) while Qt's pos is logical: at 150 % scaling the two lay half a
    screen apart, so the first twitch of the mouse picked a place on the
    circle instead of the centre."""
    if sys.platform != "win32":
        return (pos.x(), pos.y()), 1.0
    try:
        import ctypes
        from ctypes import wintypes
        pt = wintypes.POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            raise OSError("GetCursorPos")
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        return (pt.x, pt.y), screen.devicePixelRatio()
    except Exception:  # noqa: BLE001 — the first move then becomes the origin
        return None, 1.0


def gnome_osd(label, icon="audio-input-microphone-symbolic"):
    """Show text in GNOME Shell's own on-screen display (the volume pill).
    Drawn by the shell, so it never takes focus and works on Wayland. Fire
    and forget; returns False when gdbus is missing."""
    if not shutil.which("gdbus"):
        return False
    label = label.replace("'", "").replace("\\", "")
    try:
        subprocess.Popen(
            ["gdbus", "call", "--session", "--dest", "org.gnome.Shell",
             "--object-path", "/org/gnome/Shell", "--method", "org.gnome.Shell.ShowOSD",
             f"{{'icon': <'{icon}'>, 'label': <'{label}'>}}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        return True
    except Exception:
        core.log.exception("gnome osd failed")
        return False


GLOW_MS = 90           # a place lighting up when the pointer gets there: fast, it happens all the time


def blend(a: QColor, b: QColor, t: float) -> QColor:
    """The colour t of the way from a to b."""
    t = max(0.0, min(1.0, t))
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t), round(a.alpha() + (b.alpha() - a.alpha()) * t))


class PieOverlay(QWidget):
    """Translucent circle at the pointer. Never takes focus: a tool window
    shown without activation, above everything, bypassing the window
    manager on X11. Clicks go through to the window below, except while the
    pointer is on a place or an arc (set_catching): a click there picks it
    and must not reach what lies under it."""

    def __init__(self):
        # WindowTransparentForInput: a click goes through to the window below
        # (X11: an empty input shape; WA_TransparentForMouseEvents alone only
        # makes Qt ignore it, and the window below never got it).
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                 | Qt.WindowType.WindowTransparentForInput)
        if core.IS_LINUX:
            flags |= Qt.WindowType.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # macOS hides a tool window whenever another program is in front, which is
        # always so while dictating: this one stays.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        size = 2 * arc_ring(MAX_LEVELS - 1)[1] + 40      # room for every ring of arcs on any side
        self.resize(size, size)
        self.modes = []
        self.segment = None
        self.path = []
        self.half = None
        self.vec = (0.0, 0.0)
        self.badge = 0                   # windows double-clicked into the question
        self.centre = QPoint()           # where the circle sits, global
        self._catching = False
        # The chosen place lights up in GLOW_MS instead of jumping to green.
        self._lit = None
        self._glow = 1.0
        self._glow_anim = QVariantAnimation(self)
        self._glow_anim.setDuration(GLOW_MS)
        self._glow_anim.setStartValue(0.0)
        self._glow_anim.setEndValue(1.0)
        self._glow_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._glow_anim.valueChanged.connect(self._on_glow)

    def show_at(self, modes, pos: QPoint) -> QPoint:
        """Shows the circle around pos, moved in as far as it must to fit
        the screen. Returns its centre, which is then not pos."""
        self.modes = modes
        self.segment = None
        self.path = []
        self.half = None
        self.vec = (0.0, 0.0)
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        w, h = self.width(), self.height()
        x = min(max(pos.x() - w // 2, g.left()), g.right() - w)
        y = min(max(pos.y() - h // 2, g.top()), g.bottom() - h)
        self.move(x, y)
        self.set_catching(False)
        self.show()
        self.raise_()
        self.update()
        self.centre = QPoint(x + w // 2, y + h // 2)
        return self.centre

    def on_places(self, pos: QPoint, centre=False) -> bool:
        """Is pos (global) on a place of the circle or on one of its arcs,
        where a click picks it? Never beside the circle; in the centre
        ("Verbatim") only when asked (centre)."""
        if not self.isVisible():
            return False
        d = math.hypot(pos.x() - self.centre.x(), pos.y() - self.centre.y())
        return (0 if centre else DEAD_ZONE) <= d <= ring_outer(self.modes, self.segment, self.path)

    def set_catching(self, on: bool):
        """Catch clicks (on) or let them through to the window below. The
        window stays shown; only its input region changes."""
        on = bool(on)
        handle = self.windowHandle()
        if on == self._catching or handle is None:
            self._catching = on if handle is not None else False
            return
        handle.setFlag(Qt.WindowType.WindowTransparentForInput, not on)
        self._catching = on

    def hideEvent(self, event):
        self.set_catching(False)
        super().hideEvent(event)

    def set_state(self, segment, vec, path=(), half=None):
        self.segment = segment
        self.path = list(path or [])
        self.half = half
        self.vec = vec
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        # The look "Tinte" (theme.py): ink fields, the chosen one signal green with ink text.
        import theme
        active = QColor(theme.SIGNAL)
        idle = QColor(theme.SURFACE)
        idle.setAlpha(245)
        edge = QPen(QColor(theme.INK), 4)                 # the seams between the places: ink, like the site
        white = QColor(theme.TEXT)
        ink = QColor(theme.INK)
        font = QFont(theme.heading_family() or QFont().family())
        font.setPixelSize(theme.TYPE["lead"])
        font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        n = len(self.modes)
        # A hairline around the whole circle, so it holds on a light desktop
        # too; with no places only the centre shows, ringed the same way.
        p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, (RING if n else DEAD_ZONE + 3) + 1.5, (RING if n else DEAD_ZONE + 3) + 1.5)

        rect = QRectF(c.x() - RING, c.y() - RING, 2 * RING, 2 * RING)
        if n:
            step = 360.0 / n
            for i, m in enumerate(self.modes):
                p.setBrush(self._segment_colour(i, active, idle))
                p.setPen(edge)
                # Qt angles: 0 at 3 o'clock, counter-clockwise, 1/16 degree.
                start = 90 - i * step + step / 2
                p.drawPie(rect, int(start * 16), int(-step * 16))
                mid = math.radians(i * step)
                lx = c.x() + math.sin(mid) * LABEL_RADIUS
                ly = c.y() - math.cos(mid) * LABEL_RADIUS
                if m.get("halves"):
                    self._paint_halves(p, c, rect, i, step, i == self.segment, ink, white)
                p.setPen(ink if i == self.segment else white)
                w = label_width(n, LABEL_RADIUS, 160, RING - DEAD_ZONE - 8 if abs(math.sin(mid)) > 0.5 else None)
                draw_label(p, QRectF(lx - w / 2, ly - 24, w, 48), m["name"])
                if m.get("camera"):
                    draw_camera(p, QPointF(lx, ly + 30), ink if i == self.segment else white,
                                crossed=m["camera"] == "off")
                p.setFont(font)
        # The rings of arcs of the chosen place, if it has some ("Ask your
        # bot"): the first one, and after each chosen piece its own.
        rings = pieces_along(self.modes[self.segment].get("children"), self.path) if (
            n and self.segment is not None and self.segment < n) else []
        if rings:
            step = 360.0 / n
            small = QFont(font)
            small.setPixelSize(theme.TYPE["body"])
            p.setFont(small)
            for level, pieces in enumerate(rings):
                r_in, r_out = arc_ring(level)
                outer = QRectF(c.x() - r_out, c.y() - r_out, 2 * r_out, 2 * r_out)
                inner = QRectF(c.x() - r_in, c.y() - r_in, 2 * r_in, 2 * r_in)
                picked = self.path[level] if level < len(self.path) else None
                k = len(pieces)
                for j, ch in enumerate(pieces):
                    span = arc_span(n)
                    a0 = self.segment * step - span / 2 + j * span / k        # clockwise from 12 o'clock
                    shape = QPainterPath()
                    shape.arcMoveTo(outer, 90 - a0)
                    shape.arcTo(outer, 90 - a0, -span / k)
                    shape.arcTo(inner, 90 - a0 - span / k, span / k)
                    shape.closeSubpath()
                    p.setBrush(active if j == picked else idle)
                    p.setPen(edge)
                    p.drawPath(shape)
                    mid = math.radians(a0 + span / k / 2)
                    rr = (r_in + r_out) / 2
                    lx, ly = c.x() + math.sin(mid) * rr, c.y() - math.cos(mid) * rr
                    p.setPen(ink if j == picked else white)
                    p.drawText(QRectF(lx - 50, ly - 14, 100, 28), Qt.AlignmentFlag.AlignCenter, ch.get("name", ""))
            p.setFont(font)
        # Centre: no movement, typed as spoken (no model).
        p.setBrush(active if self.segment is None else QColor(theme.SURFACE_HIGH))
        p.setPen(QPen(QColor(theme.INK), 6))           # the centre stands apart, as on the site
        p.drawEllipse(c, DEAD_ZONE, DEAD_ZONE)
        p.setPen(ink if self.segment is None else white)
        p.drawText(QRectF(c.x() - DEAD_ZONE, c.y() - DEAD_ZONE, 2 * DEAD_ZONE, 2 * DEAD_ZONE),
                   Qt.AlignmentFlag.AlignCenter, tr("Verbatim"))
        if self.badge > 0:
            small = QFont(font)
            small.setPointSize(9)
            small.setBold(False)
            p.setFont(small)
            p.drawText(QRectF(c.x() - DEAD_ZONE, c.y() + 10, 2 * DEAD_ZONE, 22),
                       Qt.AlignmentFlag.AlignCenter, windows_text(self.badge))
            p.setFont(font)
        # Pointer dot, clamped to the ring so it stays visible.
        dx, dy = self.vec
        d = math.hypot(dx, dy)
        if d > 0 and n:
            s = min(d, (arc_ring(len(rings) - 1)[1] if rings else RING) - 12) / d
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(white)
            p.drawEllipse(QPointF(c.x() + dx * s, c.y() + dy * s), 6, 6)
        p.end()


    def _on_glow(self, value):
        self._glow = float(value)
        self.update()

    def _segment_colour(self, i, active, idle):
        """The place's fill: green when chosen, on its way there while it lights up."""
        if i != self.segment:
            return idle
        if self.segment != self._lit:
            self._lit = self.segment
            self._glow = 0.0
            self._glow_anim.stop()
            self._glow_anim.start()
        return blend(idle, active, self._glow)

    def _paint_halves(self, p, c, rect, i, step, chosen, ink, white):
        """A place split in two ("Ask your bot": with or without the
        picture): a line between the halves, a camera in each, and on the
        chosen place the other half veiled."""
        up = upper_half(i, len(self.modes))
        picked = up if self.half is None else self.half
        if chosen:
            other = 1 - picked
            a0 = i * step - step / 2 + other * step / 2           # clockwise from 12 o'clock
            p.setPen(Qt.PenStyle.NoPen)
            veil = QColor(ink)
            veil.setAlpha(110)
            p.setBrush(veil)
            p.drawPie(rect, int((90 - a0) * 16), int(-step / 2 * 16))
        mid = math.radians(i * step)
        line = QColor(ink if chosen else white)
        line.setAlpha(200 if chosen else 70)
        p.setPen(QPen(line, 1))
        p.drawLine(QPointF(c.x() + math.sin(mid) * DEAD_ZONE, c.y() - math.cos(mid) * DEAD_ZONE),
                   QPointF(c.x() + math.sin(mid) * RING, c.y() - math.cos(mid) * RING))
        for h in (0, 1):
            a = math.radians(i * step + (h * 2 - 1) * step / 4)
            pos = QPointF(c.x() + math.sin(a) * (RING - 24), c.y() - math.cos(a) * (RING - 24))
            color = ink if chosen else white
            if chosen and h != picked:
                color = QColor(ink)
                color.setAlpha(120)
            draw_camera(p, pos, color, crossed=(h != up))


PILL_H = 34            # height of the pill
PILL_OFFSET = (18, 14)  # from the click to the pill's top left: beside the pointer, not under it
PILL_DWELL = 0.35     # seconds the pointer rests on the pill before the circle opens again


class PillOverlay(QWidget):
    """The circle folded small while windows are clicked: a red dot that
    breathes (it is recording), the mode the release will take, and the
    number of windows double-clicked. Never takes focus or clicks."""

    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                 | Qt.WindowType.WindowTransparentForInput)
        if core.IS_LINUX:
            flags |= Qt.WindowType.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # macOS hides a tool window whenever another program is in front, which is
        # always so while dictating: this one stays.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.label = ""
        self.windows = 0
        self.anchor = QPoint()           # the click the pill sits beside
        self._pulse = 1.0
        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setDuration(1200)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setKeyValueAt(0.5, 0.35)
        self._pulse_anim.setEndValue(1.0)
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.valueChanged.connect(self._on_pulse)

    def _font(self):
        import theme
        font = QFont(theme.heading_family() or QFont().family())
        font.setPixelSize(theme.TYPE["body"])
        font.setWeight(QFont.Weight.Bold)
        return font

    def text(self):
        if self.windows > 0:
            return f"{self.label} · {windows_text(self.windows)}"
        return self.label

    def show_at(self, label, windows, anchor: QPoint):
        """Show the pill beside anchor (the click), inside the screen."""
        self.anchor = QPoint(anchor)
        self.set_text(label, windows)
        if self._pulse_anim.state() != QVariantAnimation.State.Running:
            self._pulse_anim.start()
        self.show()
        self.raise_()

    def set_text(self, label, windows):
        self.label, self.windows = label, windows
        width = QFontMetrics(self._font()).horizontalAdvance(self.text()) + PILL_H + 18
        self.resize(width, PILL_H)
        screen = QGuiApplication.screenAt(self.anchor) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        x, y = self.anchor.x() + PILL_OFFSET[0], self.anchor.y() + PILL_OFFSET[1]
        if x + width > g.right():
            x = self.anchor.x() - PILL_OFFSET[0] - width     # left of the pointer at the right edge
        if y + PILL_H > g.bottom():
            y = self.anchor.y() - PILL_OFFSET[1] - PILL_H
        self.move(max(x, g.left()), max(y, g.top()))
        self.update()

    def hideEvent(self, event):
        self._pulse_anim.stop()
        super().hideEvent(event)

    def _on_pulse(self, value):
        self._pulse = float(value)
        self.update()

    def paintEvent(self, event):
        import theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        p.setBrush(QColor(theme.SURFACE))
        p.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        dot = QColor(theme.ERROR)
        dot.setAlphaF(self._pulse)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QPointF(PILL_H / 2, self.height() / 2), 5, 5)
        p.setPen(QColor(theme.TEXT))
        p.setFont(self._font())
        p.drawText(QRectF(PILL_H - 4, 0, self.width() - PILL_H, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.end()


class RingEditor(QWidget):
    """The circle as the pie menu shows it, and below it everything that can
    sit on it. Drag an entry onto a place; from one place to another the two
    swap; off the circle the place becomes empty."""

    R, DEAD, CHIP_H, GAP = 128, 42, 30, 8
    changed = pyqtSignal()       # the places changed (a drop, a reset, other modes)
    picked = pyqtSignal(str)     # an entry clicked (not dragged): its id, to show what it does

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.modes = modes_for(cfg)
        self.slots = slot_ids(cfg, self.modes)
        self.R = self._radius()
        self.touched = isinstance(cfg.get("pie_slots"), list) and any(cfg.get("pie_slots"))
        self.drag = None            # (id, place it came from or -1)
        self.pos = QPointF()
        self.press_at = QPointF()
        self.selected = ""          # the entry whose details show below the circle
        self.chips = []             # (QRectF, entry)
        self.setMouseTracking(True)
        self.setMinimumWidth(420)
        self._layout()

    # -- data -----------------------------------------------------------------
    def set_modes(self, modes):
        """The mode list was edited: an untouched circle follows it."""
        self.modes = [m for m in modes if (m.get("name") or "").strip()]
        if not self.touched:
            self.slots = default_slots(self.cfg, self.modes)
        self._normalise()
        self._layout()
        self.update()
        self.changed.emit()

    def _radius(self):
        return {4: 128, 6: 146, 8: 164}.get(place_count(self.cfg), 128)

    def rename(self, old_id, new_id):
        """A mode got a new name (new_id) or was removed ("")."""
        if old_id in self.slots:
            self.slots = [new_id if x == old_id else x for x in self.slots]
            self.touched = True
        if self.selected == old_id:
            self.selected = new_id

    def place(self, entry_id):
        """A new entry goes onto the first empty place, if there is one."""
        if entry_id not in self.slots and "" in self.slots:
            self.slots[self.slots.index("")] = entry_id
            self.touched = True
            self.update()
            self.changed.emit()

    def set_count(self, n):
        """4, 6 or 8 places. A circle arranged by hand keeps what it can."""
        self.cfg = dict(self.cfg, pie_count=n)
        self.R = self._radius()
        self._layout()
        if self.touched:
            self.slots = fit_slots(self.slots, place_count(self.cfg))
        else:
            self.slots = default_slots(self.cfg, self.modes)
        self._normalise()
        self.update()
        self.changed.emit()

    def count(self) -> int:
        return place_count(self.cfg)

    def _normalise(self):
        """ "Ask without picture" sits next to "Ask your bot" when it has two
        places, and nowhere when it has one."""
        if not two_ask_places(self.cfg):
            self.slots = ["" if x == ASK_NOPIC_ID else x for x in self.slots]
        elif ASK_ID in self.slots and ASK_NOPIC_ID not in self.slots:
            n = len(self.slots)
            beside = (self.slots.index(ASK_ID) - 1) % n
            if not self.slots[beside]:
                self.slots[beside] = ASK_NOPIC_ID
            elif "" in self.slots:
                self.slots[self.slots.index("")] = ASK_NOPIC_ID

    def waiting_ask(self) -> bool:
        """ "Ask your bot" sits on the circle, but no agent is set up yet."""
        return ASK_ID in self.slots and bool(ask_entry(self.cfg).get("setup"))

    def slot_ids(self):
        """What to save: None while the user never changed the circle."""
        return list(self.slots) if self.touched else None

    def reset(self):
        self.touched = False
        self.slots = default_slots(self.cfg, self.modes)
        self._normalise()
        self.update()
        self.changed.emit()

    def _entries(self):
        return catalog(self.cfg, self.modes)

    # -- geometry ---------------------------------------------------------------
    def _centre(self):
        return QPointF(self.width() / 2, self.R + 8)

    def _layout(self):
        fm = self.fontMetrics()
        rows, row, width = [], [], 0
        for e in self._entries():
            w = fm.horizontalAdvance(e["name"]) + 26
            if row and width + w + self.GAP > max(self.width(), 420) - 8:
                rows.append((row, width))
                row, width = [], 0
            row.append((e, w))
            width += w + (self.GAP if len(row) > 1 else 0)
        if row:
            rows.append((row, width))
        self.chips = []
        y = 2 * self.R + 28
        for row, width in rows:
            x = (self.width() - width) / 2
            for e, w in row:
                self.chips.append((QRectF(x, y, w, self.CHIP_H), e))
                x += w + self.GAP
            y += self.CHIP_H + self.GAP
        self.setFixedHeight(int(y + 4))

    def resizeEvent(self, event):
        self._layout()

    def _place_at(self, p):
        d = p - self._centre()
        if math.hypot(d.x(), d.y()) > self.R + 14:
            return None
        return segment_for(d.x(), d.y(), len(self.slots)) if math.hypot(d.x(), d.y()) >= self.DEAD else None

    # -- mouse ------------------------------------------------------------------
    def mousePressEvent(self, event):
        p = event.position()
        place = self._place_at(p)
        if place is not None and self.slots[place]:
            self.drag = (self.slots[place], place)
        else:
            hit = [e for r, e in self.chips if r.contains(p)]
            self.drag = (hit[0]["id"], -1) if hit else None
        self.pos = self.press_at = p
        self.update()

    def mouseMoveEvent(self, event):
        if self.drag:
            self.pos = event.position()
            self.update()

    def mouseReleaseEvent(self, event):
        if not self.drag:
            return
        item, origin = self.drag
        self.drag = None
        p = event.position()
        if (p - self.press_at).manhattanLength() < 6:
            # A click, not a drag: show what the entry does.
            self.selected = item
            self.update()
            self.picked.emit(item)
            return
        place = self._place_at(p)
        d = p - self._centre()
        if place is not None:
            self.slots = drop(self.slots, item, place)
            self.touched = True
        elif origin >= 0 and math.hypot(d.x(), d.y()) > self.R + 14:
            self.slots = drop(self.slots, "", origin)
            self.touched = True
        self.update()
        self.changed.emit()

    # -- picture ----------------------------------------------------------------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        import theme
        active, idle = QColor(theme.SIGNAL), QColor(theme.SURFACE)
        edge = QPen(QColor(theme.INK), 4)
        white, ink, faint = QColor(theme.TEXT), QColor(theme.INK), QColor(theme.TEXT_FAINT)
        by_id = {e["id"]: e for e in self._entries()}
        c = self._centre()
        n = len(self.slots)
        target = self._place_at(self.pos) if self.drag else None
        rect = QRectF(c.x() - self.R, c.y() - self.R, 2 * self.R, 2 * self.R)
        font = QFont(theme.heading_family() or self.font().family())
        font.setPixelSize(theme.TYPE["body"] + 1)
        font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, self.R + 1.5, self.R + 1.5)
        step = 360.0 / n
        for i, item_id in enumerate(self.slots):
            p.setBrush(active if i == target else idle)
            p.setPen(edge)
            p.drawPie(rect, int((90 - i * step + step / 2) * 16), int(-step * 16))
            entry = by_id.get(item_id)
            moving = self.drag is not None and self.drag[1] == i
            label = "" if moving else (entry["name"] if entry else tr("empty"))
            mid = math.radians(i * step)
            r = (self.DEAD + self.R) / 2
            lx, ly = c.x() + math.sin(mid) * r, c.y() - math.cos(mid) * r
            p.setPen(ink if i == target else (white if entry and not entry.get("setup") else faint))
            # Left and right the ring is narrow: there long names wrap or shrink.
            w = label_width(n, r, 150, self.R - self.DEAD - 4 if abs(math.sin(mid)) > 0.5 else None)
            draw_label(p, QRectF(lx - w / 2, ly - 22, w, 44), label)
            p.setFont(font)
        p.setBrush(QColor(theme.SURFACE_HIGH))
        p.setPen(QPen(QColor(theme.INK), 6))
        p.drawEllipse(c, self.DEAD, self.DEAD)
        p.setPen(white)
        p.drawText(QRectF(c.x() - self.DEAD, c.y() - self.DEAD, 2 * self.DEAD, 2 * self.DEAD),
                   Qt.AlignmentFlag.AlignCenter, tr("Verbatim"))
        chip_font = QFont(self.font())
        p.setFont(chip_font)
        for r, e in self.chips:
            on_ring = e["id"] in self.slots
            lifted = self.drag is not None and self.drag == (e["id"], -1)
            p.setBrush(Qt.BrushStyle.NoBrush)
            # On the circle: a line in the text colour; the green stays for the place a chip is dropped on,
            # and for the entry whose details show below.
            p.setPen(QPen(active, 2.5) if e["id"] == self.selected else
                     QPen(white if on_ring else QColor(theme.LINE_STRONG), 1.5))
            p.drawRoundedRect(r, self.CHIP_H / 2, self.CHIP_H / 2)
            p.setPen(faint if lifted else white)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, e["name"])
        if self.drag:
            name = by_id.get(self.drag[0], {}).get("name", "")
            w = p.fontMetrics().horizontalAdvance(name) + 26
            r = QRectF(self.pos.x() - w / 2, self.pos.y() - self.CHIP_H - 6, w, self.CHIP_H)
            p.setBrush(active)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, self.CHIP_H / 2, self.CHIP_H / 2)
            p.setPen(ink)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, name)
