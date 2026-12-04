"""Ask your bot: a spoken question, with the window it was asked in, sent to
any service that speaks the OpenAI-compatible chat API (Hermes, Open WebUI,
LiteLLM, LM Studio, Ollama, n8n ...). The answer streams back in pieces.

Optional: without a bot URL in the settings nothing here is used and the
circle has no "Ask your bot" entry. Nothing is tailored to one service; the
window context travels as plain text in the system message, so an agent can
look things up itself and a bare model at least sees what the user saw.
"""
import base64
import json
import re
from typing import Iterator

import requests

import core
from i18n import tr

SYSTEM_PROMPT = (
    "You are the assistant behind Brepper, a voice tool on the user's computer. "
    "The user asks by voice and usually means the window they were in when they asked. "
    "Answer briefly and in the language of the question. "
    "Use tools only when the question needs them; the context below is often enough. "
    "What the user sees is in that context and, if attached, in the picture of the window: "
    "do not open a browser of your own or log in anywhere to look at it. "
    "Put any text meant to be sent or pasted (an email, message, reply, letter or snippet) "
    "inside a fenced block ```text ... ``` and keep explanations outside it."
)

# Added when Brepper asks at /responses, where it shows the cards the tools
# return: the bot need not retell them (other channels of the same bot do
# not show cards, so the tools themselves cannot know).
CARDS_NOTE = (
    "This window shows the cards your tools return (events, tasks, contacts, documents, bills, "
    "prepared emails, drafted letters and invoices, WhatsApp drafts, photos, unknown email addresses, questions to confirm) "
    "under your answer, so the user sees their rows already: "
    "do not list those rows again, answer in a sentence or two and point out only what matters."
)

# How long the bot may think before it answers. Sent as Hermes' per-request
# model_options; "" leaves it to the service. Services that refuse the field
# get the question again without it.
REASONING_LEVELS = ["", "none", "low", "medium", "high"]
# The pieces of the arc that opens on "Ask your bot" in the circle.
REASONING_CHOICES = [("none", "Off"), ("low", "Short"), ("medium", "Normal"), ("high", "Thorough")]


def configured(cfg) -> bool:
    return bool((cfg.get("bot_url") or "").strip())


def context_text(info) -> str:
    """The window context (a wm.WMInfo) as lines for the system message;
    empty when nothing is known."""
    lines = []
    if info is not None:
        if info.app_name:
            lines.append(f"Program: {info.app_name}")
        if info.window_title:
            lines.append(f"Window title: {info.window_title}")
        if getattr(info, "url", ""):
            label = "Address" if getattr(info, "url_source", "") == "document" else "Address (as the address bar shows it)"
            lines.append(f"{label}: {info.url}")
        if info.selection.strip():
            lines.append("Marked text, which the question is about:\n" + info.selection.strip())
    return "\n".join(lines)


def build_messages(question: str, info=None, image_jpeg: bytes = b"", more=()):
    """System message with the window context, the question as the user
    message; with image_jpeg (a picture of the window) the user message
    carries it as an OpenAI image part. more: (info, image_jpeg) of the
    windows the user double-clicked while asking, in that order: the
    question is then about those, and info and image_jpeg (the window at
    the press) stay out."""
    system = SYSTEM_PROMPT
    more = [(i, j) for i, j in more or ()]
    pictures = [image_jpeg] if image_jpeg and not more else []
    if not more:
        ctx = context_text(info)
        if ctx:
            system += "\n\nContext, read from the window when the hotkey was pressed:\n" + ctx
        if image_jpeg:
            system += "\nThe attached picture shows that window as the user saw it."
    else:
        system += (f"\n\nThe user brought {len(more)} window{'s' if len(more) > 1 else ''} into this question "
                   f"by clicking {'them' if len(more) > 1 else 'it'} while asking.")
        for n, (inf, jpeg) in enumerate(more, 1):
            ctx = context_text(inf)
            system += f"\n\nWindow {n}:\n" + (ctx or "nothing known") + ("\nIts picture is attached." if jpeg else "")
            if jpeg:
                pictures.append(jpeg)
        if len(pictures) > 1:
            system += "\nThe attached pictures follow the order of the windows."
    user = question
    if pictures:
        user = [{"type": "text", "text": question}] + [_image_part(p) for p in pictures]
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _image_part(jpeg: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}}


def follow_up_message(question: str, more=()) -> dict:
    """A follow-up question as the user message. more: (info, image_jpeg) of
    the windows the user clicked while asking it; their context goes with
    the question, their pictures as image parts in that order."""
    more = [(i, j) for i, j in more or ()]
    if not more:
        return {"role": "user", "content": question}
    text = question + f"\n\nThe user brought {len(more)} more window{'s' if len(more) > 1 else ''} into this question:"
    for n, (inf, jpeg) in enumerate(more, 1):
        text += f"\n\nWindow {n}:\n" + (context_text(inf) or "nothing known") + ("\nIts picture is attached." if jpeg else "")
    pictures = [j for _, j in more if j]
    if not pictures:
        return {"role": "user", "content": text}
    if len(pictures) > 1:
        text += "\nThe attached pictures follow the order of the windows."
    return {"role": "user", "content": [{"type": "text", "text": text}] + [_image_part(p) for p in pictures]}


class BotClient:
    def __init__(self, url: str, key: str = "", model: str = "", reasoning: str = ""):
        self.url = url.strip().rstrip("/")
        self.key = key.strip()
        self.model = model.strip()
        self.reasoning = reasoning if reasoning in REASONING_LEVELS else ""
        # The Responses API's id of the answer just streamed; the next turn
        # passes it as previous_response_id (stream(previous=...)).
        self.response_id = ""
        # Hermes' own session of the conversation and its profile, for
        # "Continue in terminal" (terminal.py); "" from other bots.
        self.session_id = ""
        self.session_profile = ""
        self._response = None       # the request being read, for cancel()
        self._cancelled = False

    def cancel(self) -> None:
        """Ends the running turn from another thread (the answer window was
        closed): the connection closes, the stream ends. A service that never
        answers (no network) no longer holds the turn until the timeout."""
        self._cancelled = True
        r = self._response
        if r is not None:
            try:
                r.close()
            except Exception:  # noqa: BLE001 — closing a dead connection may complain
                pass

    def _post(self, path, body, timeout):
        if self._cancelled:
            raise RuntimeError("Stopped.")
        r = requests.post(self.url + path, json=body, headers=self._headers(), stream=True, timeout=timeout)
        self._response = r
        if self._cancelled:
            r.close()
            raise RuntimeError("Stopped.")
        return r

    def _headers(self):
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    # Bot addresses that answered /responses with "not here": they get /chat/completions.
    _no_responses: set = set()

    def stream(self, messages, timeout=(5, 180), previous: str = "") -> Iterator:
        """Pieces of the answer (str) as they arrive, a Progress for each step
        the bot takes meanwhile, and Cards for what its tools found.

        Bots that speak the OpenAI Responses API (/responses, Hermes does) are
        asked there: its stream carries every tool call and every tool result,
        and results may hold cards (cards_of). Every other bot is asked at
        /chat/completions as before, with text and Hermes' progress events
        only. Raises on HTTP and network errors; error_message() turns those
        into a sentence."""
        if self.url not in self._no_responses:
            started = False
            try:
                for piece in self._stream_responses(messages, timeout, previous):
                    started = True
                    yield piece
                return
            except _NoResponses:
                self._no_responses.add(self.url)
            except RuntimeError as e:
                # The service failed on the conversation it kept before it
                # did anything (Hermes cannot read a picture its tools took
                # in an earlier turn: "malformed base64 media data"). Once
                # more with the whole conversation from here, which starts
                # a fresh one there.
                if not previous or started:
                    raise
                core.log.info("bot failed on its kept conversation (%s), asking with the whole one", e)
                yield from self._stream_responses(messages, timeout, "")
                return
        yield from self._stream_chat(messages, timeout)

    def _stream_responses(self, messages, timeout, previous="") -> Iterator:
        """With `previous` (the id of this conversation's last answer) the
        service carries the conversation on itself, with what its tools did
        and found in it: only the new question goes. Without that, the
        follow-up sends the conversation as text and the bot no longer
        knows what its tools found (it prepared an email again before
        sending it). A service that does not know the id gets the whole
        conversation as before."""
        instructions, items = responses_input(messages)
        body = {"input": items, "stream": True, "instructions": (instructions + "\n\n" + CARDS_NOTE).strip()}
        if previous and items:
            body.update(previous_response_id=previous, input=items[-1:])
        if self.model:
            body["model"] = self.model
        if self.reasoning:
            body["model_options"] = {"reasoning_effort": self.reasoning}
            body["reasoning"] = {"effort": self.reasoning}
        r = self._post("/responses", body, timeout)
        if "previous_response_id" in body and r.status_code in (400, 404, 409, 422):
            r.close()                           # gone or not known: the whole conversation instead
            del body["previous_response_id"]
            body["input"] = items
            r = self._post("/responses", body, timeout)
        for field in ("model_options", "reasoning"):
            if r.status_code not in (400, 422) or field not in body:
                break
            r.close()
            del body[field]
            r = self._post("/responses", body, timeout)
        with r:
            if r.status_code in (404, 405, 501):
                raise _NoResponses()            # nothing has been yielded yet
            self.session_id = (r.headers.get("X-Hermes-Session-Id") or "").strip()
            # Through the workstation (server/app.py) the profile comes along; here it is in the address.
            self.session_profile = (r.headers.get("X-Brepper-Hermes-Profile") or "").strip() or (
                re.search(r"/p/([a-z0-9][a-z0-9_-]*)/v1$", self.url) or [None, ""])[1]
            if r.status_code >= 400:
                r.brepper_detail = server_error_text(r)
            r.raise_for_status()
            if "text/event-stream" not in r.headers.get("Content-Type", ""):
                raise _NoResponses()            # not a Responses stream: ask the usual way
            r.encoding = "utf-8"
            thinking = ThinkingFilter()
            got_text = seen = False
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                try:
                    data = json.loads(line[5:].strip())
                except ValueError:
                    continue
                kind = data.get("type", "") if isinstance(data, dict) else ""
                notice = notice_of(data) if seen else None
                if notice is not None:
                    yield notice                # Hermes about itself: its model is not reachable
                    continue
                if kind in ("response.created", "response.completed") and isinstance(data.get("response"), dict):
                    self.response_id = str(data["response"].get("id") or self.response_id)
                if not seen:
                    if not (kind.startswith("response.") or kind == "error"):
                        # Some "OpenAI-compatible" servers answer every path the chat way.
                        raise _NoResponses()
                    seen = True
                if kind == "response.output_text.delta":
                    piece = thinking.feed(str(data.get("delta") or ""))
                    if piece:
                        got_text = True
                        yield piece
                elif kind in ("response.output_item.added", "response.output_item.done"):
                    item = data.get("item") or {}
                    if kind.endswith("added") and item.get("type") == "function_call":
                        step = progress_of_call(item.get("name", ""), item.get("arguments", ""))
                        if step is not None:
                            yield step
                    elif kind.endswith("done") and item.get("type") == "function_call_output":
                        found = cards_of(_output_text(item.get("output")))
                        if found:
                            yield Cards(found)
                    elif kind.endswith("done") and item.get("type") == "message" and not got_text:
                        text = strip_thinking("".join(
                            p.get("text", "") for p in item.get("content") or [] if isinstance(p, dict)))
                        if text:
                            got_text = True
                            yield text
                elif kind in ("response.failed", "error"):
                    err = (data.get("response") or {}).get("error") or data.get("error") or data
                    raise RuntimeError(str(err.get("message") if isinstance(err, dict) else err)[:300])
                elif kind == "response.completed":
                    break
            if not seen:
                raise _NoResponses()

    def _stream_chat(self, messages, timeout) -> Iterator:
        body = {"messages": messages, "stream": True}
        if self.model:
            body["model"] = self.model
        if self.reasoning:
            # Hermes reads model_options, OpenAI-style services reasoning_effort.
            body["model_options"] = {"reasoning_effort": self.reasoning}
            body["reasoning_effort"] = self.reasoning
        r = self._post("/chat/completions", body, timeout)
        # A service that refuses a field it does not know gets the question
        # again without it: first without Hermes' field, then without both.
        for field in ("model_options", "reasoning_effort"):
            if r.status_code not in (400, 422) or field not in body:
                break
            r.close()
            del body[field]
            r = self._post("/chat/completions", body, timeout)
        with r:
            if r.status_code >= 400:
                r.brepper_detail = server_error_text(r)     # read now: the stream closes with the error
            r.raise_for_status()
            if "text/event-stream" not in r.headers.get("Content-Type", ""):
                text = strip_thinking(r.json()["choices"][0]["message"].get("content") or "")
                if text:
                    yield text
                return
            r.encoding = "utf-8"    # event streams often name no charset; requests would guess Latin-1
            thinking = ThinkingFilter()
            event = ""
            for line in r.iter_lines(decode_unicode=True):
                if not line:
                    event = ""              # an empty line ends an event
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if event:
                    step = progress_of(payload) if event == "hermes.tool.progress" else None
                    if step is not None:
                        yield step
                    continue                # other named events are not the answer
                if payload == "[DONE]":
                    break
                try:
                    delta = json.loads(payload)["choices"][0].get("delta") or {}
                except (ValueError, LookupError, TypeError):
                    continue
                piece = thinking.feed(delta.get("content") or "")
                if piece:
                    yield piece


class _NoResponses(Exception):
    """The bot has no Responses API: ask at /chat/completions."""


def responses_input(messages):
    """Chat messages as Responses input: (instructions, items). The system
    message becomes the instructions; text and image parts their Responses
    kinds."""
    instructions, items = [], []
    for m in messages:
        role, content = m.get("role"), m.get("content")
        if role == "system":
            instructions.append(content if isinstance(content, str) else
                                " ".join(p.get("text", "") for p in content or [] if isinstance(p, dict)))
            continue
        text_kind = "output_text" if role == "assistant" else "input_text"
        parts = []
        for p in ([{"type": "text", "text": content}] if isinstance(content, str) else content or []):
            if p.get("type") == "text":
                parts.append({"type": text_kind, "text": p.get("text", "")})
            elif p.get("type") == "image_url":
                url = (p.get("image_url") or {}).get("url", "")
                if url:
                    parts.append({"type": "input_image", "image_url": url})
        items.append({"role": role, "content": parts})
    return "\n\n".join(i for i in instructions if i), items


def _output_text(output) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return "".join(p.get("text", "") for p in output if isinstance(p, dict))
    return ""


class Cards(list):
    """What a tool found, as cards ({"type": "events_found", ...}), yielded by
    BotClient.stream between the pieces of the answer. cards.py shows them."""


def cards_of(text: str) -> list:
    """The cards in a tool result: any {"cards": [{"type": ...}, ...]} in the
    JSON, also inside the string-wrapped results MCP tools hand back. The
    open format Yorik uses; any tool may return it."""
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return []
    try:
        data = json.loads(text[i:j + 1])
    except ValueError:
        return []
    found = []

    def walk(d, depth=0):
        if depth > 5:
            return
        if isinstance(d, str):
            if d.lstrip().startswith("{"):
                try:
                    walk(json.loads(d), depth + 1)
                except ValueError:
                    pass
            return
        if isinstance(d, list):
            for x in d:
                walk(x, depth + 1)
            return
        if not isinstance(d, dict):
            return
        cards = d.get("cards")
        if isinstance(cards, list):
            found.extend(c for c in cards if isinstance(c, dict) and isinstance(c.get("type"), str))
            return
        for key in ("result", "structuredContent", "content", "text"):
            if key in d:
                walk(d[key], depth + 1)
    walk(data)
    return found


# Steps that are the agent finding its own tools: no line of their own.
_QUIET_TOOLS = {"tool_search", "tool_describe", "skill_view"}


def progress_of_call(name: str, arguments="") -> "Progress | None":
    """A tool call from the Responses stream as a Progress line
    ("yorik: check_calendar"); None for the agent's own bookkeeping."""
    names = [name]
    if name == "tool_call":              # Hermes' deferred tools: the calls are in the arguments
        try:
            names = [c.get("name", "") for c in json.loads(arguments or "{}").get("calls") or []]
        except (ValueError, AttributeError):
            names = []
    shown = []
    for n in names:
        if not n or n in _QUIET_TOOLS:
            continue
        if n.startswith("mcp__") and n.count("__") >= 2:
            _, server, tool = n.split("__", 2)
            n = f"{server}: {tool}"
        shown.append(n)
    return Progress(", ".join(shown)) if shown else None


class Progress:
    """A step the bot is taking before it answers (Hermes: a tool call), as
    one short line: "🔍 web_search: fish audio". Yielded by BotClient.stream
    between the pieces of the answer."""
    MAX = 90

    def __init__(self, text: str):
        text = " ".join(text.split())
        self.text = text if len(text) <= self.MAX else text[:self.MAX - 1] + "…"

    def __eq__(self, other):
        return isinstance(other, Progress) and other.text == self.text

    def __repr__(self):
        return f"Progress({self.text!r})"


class Notice(Progress):
    """A word of the service about itself while the answer waits: Hermes
    says its model is not reachable and that it tries again. Shown in the
    answer window instead of "Asking..."; not a step of the bot's."""
    MAX = 160


_RETRY = re.compile(r"retrying automatically in (\d+)\s*s\s*\(cycle (\d+)/(\d+)\)", re.I)


def notice_of(data) -> "Notice | None":
    """A Hermes "hermes.status" event (data without a "type") as Notice:
    the model behind Hermes is not reachable, in the user's language when
    it is the known line, else Hermes' own words. None for anything else."""
    if not isinstance(data, dict) or "type" in data:
        return None
    text = re.sub(r"^[^\w(]+", "", str(data.get("text") or "")).strip()   # no leading emoji
    if not text or str(data.get("kind") or "") not in ("lifecycle", "warning", "error", "status"):
        return None
    m = _RETRY.search(text)
    if m and "unavailable" in text.lower():
        return Notice(tr("The language model behind the bot is not reachable. Trying again in {s} s "
                         "({n} of {total}).", s=m.group(1), n=m.group(2), total=m.group(3)))
    return Notice(text.split("; cancel")[0])


def progress_of(payload: str):
    """A Hermes "hermes.tool.progress" event as Progress, None for the
    "completed" ones and anything unreadable."""
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("status") != "running":
        return None
    label = str(data.get("label") or data.get("tool") or "").strip()
    if not label:
        return None
    emoji = str(data.get("emoji") or "").strip()
    return Progress(f"{emoji} {label}" if emoji else label)


class ThinkingFilter:
    """Drops <think>...</think> from a stream of pieces: llama.cpp, vLLM and
    others put a model's reasoning into the answer that way. Tags may be split
    across pieces, so a possible start of a tag is held back until it is clear."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.inside = False
        self.held = ""

    def feed(self, piece: str) -> str:
        text, out = self.held + piece, []
        self.held = ""
        while text:
            tag = self.CLOSE if self.inside else self.OPEN
            i = text.find(tag)
            if i >= 0:
                if not self.inside:
                    out.append(text[:i])
                text = text[i + len(tag):]
                self.inside = not self.inside
                continue
            keep = next((k for k in range(len(tag) - 1, 0, -1) if text.endswith(tag[:k])), 0)
            if not self.inside:
                out.append(text[:len(text) - keep])
            self.held = text[len(text) - keep:]
            break
        return "".join(out)


def strip_thinking(text: str) -> str:
    f = ThinkingFilter()
    return (f.feed(text) + ("" if f.inside else f.held)).strip()


def server_error_text(r) -> str:
    """The service's own words about an error ("model is required"), short."""
    try:
        data = r.json()
        err = data.get("error") if isinstance(data, dict) else None
        msg = err.get("message") if isinstance(err, dict) else (err or data.get("detail") or data.get("message"))
        return str(msg)[:200] if msg else ""
    except Exception:
        try:
            return (r.text or "").strip()[:200]
        except Exception:
            return ""


def test_connection(url: str, key: str = "", model: str = "", timeout: float = 5.0):
    """(ok, message): lists the server's models, like the written-text test."""
    import polish
    return polish.test_external(url, key, model, timeout)


def error_message(exc: Exception, url: str = "") -> str:
    """One sentence for the answer window instead of a traceback."""
    if isinstance(exc, requests.exceptions.ConnectionError):
        return tr("Your bot at {url} does not answer. Is it running?", url=url)
    if isinstance(exc, requests.exceptions.Timeout):
        return tr("Your bot took too long to answer.")
    if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
        if exc.response.status_code in (401, 403):
            return tr("Your bot did not accept the key. Check it in Settings → Bot.")
        detail = getattr(exc.response, "brepper_detail", "")
        if detail:
            return tr("Your bot answered with error {code}: {detail}", code=exc.response.status_code, detail=detail)
        return tr("Your bot answered with error {code}.", code=exc.response.status_code)
    core.log.exception("bot request failed")
    return tr("Asking your bot failed: {err}", err=exc)
