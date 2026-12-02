"""Cards from a bot's tools, shown under its answer in the answer window.

A card is a dict with a "type" (bot.cards_of finds them in tool results).
The format is Yorik's, open to any tool: a tool that returns
{"cards": [{"type": "events_found", "events": [...]}]} gets its findings
shown here instead of retold in prose. Types this module does not know are
left out; the bot's own words still describe them.

    events_found     events: title, starts_at, ends_at, all_day, who
    tasks_found      tasks: title, due_date, done
    contacts_found   contacts: display_name, phone(s), email(s); a click on a name says
                     "I mean …" to the bot (to pick one when it asks which)
    contact_picker   the same, when the bot asks which of several people is meant
    documents_found  documents: title, created / date, url (opens the document)
    bills_found      bills: vendor / title, amount, currency, due_date
    email_ready      to, subject, preview, attachment_filename(s): staged, not sent;
                     body, from, accounts: the whole text, so the window can offer Edit
    confirm          title, text: something waits for the user's yes or no (its buttons)

A card with a "uid" can be closed by a later card naming it in "card_uid":
its title then says what became of it and its buttons go, also in an
earlier turn of the conversation (nobody presses Send for an email that
already went out):

    email_sent       to, subject, card_uid: that email_ready card's email went out
    done             card_uid, text: that card is dealt with; text says how ("Deleted")
    attachments_found  subject, attachments: filename, size_bytes (an email's files)
    document_filed   filename, visibility, already_filed: put into the document archive
    writing_draft_created  kind (letter / invoice / quote), recipient, subject, preview, missing
    email_recipient_check  typed, suggestions: an address nobody used; the buttons pick one
    whatsapp_draft_created recipient, text, attachment: drafted, not sent (Copy / Insert)
    photos_found     photos: id, original_name, taken_at, url (the photo, also its thumbnail)

A card may bring buttons: "actions": [{"id", "label", "say"}]. Pressing
one says `say` to the bot as the user's next message ("Yes, send the
prepared email to … now."), so any agent can act on it with its own
tools. An action with a "url" instead (http or https) opens it: a file to
look at, e.g. Yorik's 30-minute link to an invoice; Brepper shows it in its
own window (viewer.py). A found document may carry such a "url" too: its
title becomes the link. The window gives each of them an "_href" before it
renders. A photo with a "url" also gets a "_thumb": the picture's
address in the window, which loads it in the background (brepper:thumb/n).

to_markdown() turns them into Markdown for the window. No Qt.
"""
import datetime as dt
import re

from i18n import tr

MAX_ROWS = 12
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def openable(url) -> bool:
    """A card button may open this: http(s) only (no file:, no javascript:),
    and nothing that would end the Markdown link early."""
    return (isinstance(url, str) and re.match(r"https?://[^\s()<>\[\]]+$", url) is not None)


def _esc(text) -> str:
    return re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", " ".join(str(text or "").split()))


def _date(value):
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        try:
            return dt.datetime.strptime(str(value)[:10], "%Y-%m-%d")
        except ValueError:
            return None


def _day(d: dt.datetime) -> str:
    return f"{tr(_WEEKDAYS[d.weekday()])} {d.day:02d}.{d.month:02d}."


def _rows(items, line, kind_title):
    items = [x for x in items or [] if isinstance(x, dict)]
    if not items:
        return ""
    out = [f"**{kind_title}** ({len(items)})", ""]
    out += [f"- {line(x)}" for x in items[:MAX_ROWS]]
    if len(items) > MAX_ROWS:
        out.append(f"- {tr('… and {n} more', n=len(items) - MAX_ROWS)}")
    return "\n".join(out)


def _event(e) -> str:
    start, end = _date(e.get("starts_at")), _date(e.get("ends_at"))
    if start is None:
        when = _esc(e.get("date") or "")
    elif e.get("all_day"):
        when = f"{_day(start)}, {tr('all day')}"
    else:
        when = f"{_day(start)}, {start:%H:%M}" + (f"–{end:%H:%M}" if end and end.date() == start.date() else "")
    who = e.get("who") or e.get("person") or ""
    return " · ".join(x for x in (when, _esc(e.get("title") or tr("(no title)")), _esc(who)) if x)


def _task(t, today) -> str:
    parts = [("~~" + _esc(t.get("title")) + "~~") if t.get("done") else _esc(t.get("title") or tr("(no title)"))]
    due = _date(t.get("due_date"))
    if due is not None:
        parts.append(tr("due {day}", day=_day(due)))
        if not t.get("done") and due.date() < today:
            parts.append("**" + tr("overdue") + "**")
    return " · ".join(parts)


def _first(d, *keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, list):
            v = next((x for x in v if x), "")
            if isinstance(v, dict):
                v = v.get("value") or v.get("number") or v.get("email") or ""
        if v:
            return str(v)
    return ""


def _contact(c) -> str:
    """A contact; its name is a link when the window made it one: a click
    tells the bot which person is meant (pick_words)."""
    name = _esc(_first(c, "display_name", "name"))
    if name and c.get("_href"):
        name = f"[{name}]({c['_href']})"
    return " · ".join(x for x in (name, _esc(_first(c, "phone", "phones", "mobile")),
                                  _esc(_first(c, "email", "emails"))) if x)


def pick_words(c) -> str:
    """What a click on a contact says to the bot: the name and how to reach
    them, so the bot knows the very one even among people of one name."""
    name = str(_first(c, "display_name", "name") or "").strip()
    reach = str(_first(c, "email", "emails") or _first(c, "phone", "phones", "mobile") or "").strip()
    if not name:
        return ""
    return tr("I mean {who}.", who=f"{name} ({reach})" if reach else name)


def _document(d) -> str:
    when = _date(_first(d, "created", "created_date", "date", "added"))
    title = _esc(_first(d, "title", "original_file_name", "name") or tr("(no title)"))
    if d.get("_href"):
        title = f"[{title}]({d['_href']})"
    return " · ".join(x for x in (title, f"{when:%d.%m.%Y}" if when else "") if x)


def label_name(label) -> str:
    """The file a button names ("View: invoice.pdf" → "invoice.pdf"), else ""."""
    head, sep, name = str(label or "").partition(": ")
    return name.strip() if sep else ""


def _bill(b) -> str:
    amount = _first(b, "amount", "total", "total_amount")
    currency = _first(b, "currency") or ("€" if amount else "")
    due = _date(_first(b, "due_date", "due"))
    return " · ".join(x for x in (
        _esc(_first(b, "vendor", "title", "name", "counterparty") or tr("(no title)")),
        f"{_esc(amount)} {_esc(currency)}".strip() if amount else "",
        tr("due {day}", day=_day(due)) if due else "") if x)


def attachments_of(c) -> list:
    return [f for f in (c.get("attachment_filenames") or []) if f] or (
        [c["attachment_filename"]] if c.get("attachment_filename") else [])


def _email(c) -> str:
    """With the whole text ("body"), the text is a block of its own: Copy
    and Insert take just it, and "Edit" (the window's) changes it."""
    files = attachments_of(c)
    lines = ([f"{tr('From:')} {_esc(c['from'])}"] if c.get("from") else []) + [
        f"{tr('To:')} {_esc(c.get('to'))}", f"{tr('Subject:')} {_esc(c.get('subject'))}"]
    if files:
        lines.append(f"{tr('Attachment:')} {', '.join(_esc(f) for f in files)}")
    title = c.get("_done") or tr("Email prepared, not sent")
    out = [f"**{title}**", "", "  \n".join(lines)]
    body = str(c.get("body") or "").replace("`" * 3, "´´´").strip()
    if body:
        out += ["", "```text", body, "```"]
    elif c.get("preview"):
        out += ["", "> " + _esc(c["preview"])]
    return "\n".join(out)


CLOSING = ("email_sent", "done")


def done_label(c) -> str:
    """What the card a closing card names says it became."""
    if c.get("type") == "email_sent":
        return tr("Email sent")
    return " ".join(str(c.get("text") or "").split()) or tr("Done")


def _done(c) -> str:
    """Shown on its own only when the window has no card it closes."""
    return "" if c.get("_shown_on") else f"**{_esc(done_label(c))}**"


def _confirm(c) -> str:
    title = c.get("_done") or c.get("title") or tr("Please confirm")
    out = f"**{_esc(title)}**"
    if c.get("text"):
        out += "\n\n" + _esc(c["text"])
    return out


def _email_sent(c) -> str:
    """The email went out. Shown on its own only when the window has no
    card of it to mark as sent (the window sets "_shown_on" otherwise)."""
    if c.get("_shown_on"):
        return ""
    lines = [f"{tr('To:')} {_esc(c.get('to'))}"] + (
        [f"{tr('Subject:')} {_esc(c['subject'])}"] if c.get("subject") else [])
    return f"**{tr('Email sent')}**\n\n" + "  \n".join(lines)


def _size(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


def _attachments(c) -> str:
    files = [f for f in c.get("attachments") or [] if isinstance(f, dict)]
    if not files:
        return ""
    head = f"**{tr('Attachments')}** ({len(files)})" + (f" · {_esc(c['subject'])}" if c.get("subject") else "")
    if any(isinstance(a, dict) and a.get("_href") for a in c.get("actions") or []):
        return head                      # the buttons name the files
    return "\n".join([head, ""] + [f"- {' · '.join(x for x in (_esc(f.get('filename')), _size(f.get('size_bytes'))) if x)}"
                                    for f in files[:MAX_ROWS]])


_VISIBLE = {"private": "only you", "parents": "the parents", "shared": "everyone at home", "business": "the business"}


def _filed(c) -> str:
    title = tr("Already in Paperless") if c.get("already_filed") else tr("Filed in Paperless")
    line = _esc(c.get("filename") or tr("(no title)"))
    if c.get("visibility") in _VISIBLE:
        line += " · " + tr("visible to {who}", who=tr(_VISIBLE[c["visibility"]]))
    return f"**{title}**\n\n{line}"


_DRAFT_TITLES = {"letter": "Letter drafted", "invoice": "Invoice drafted, no number yet",
                 "quote": "Quote drafted, no number yet"}


def _writing(c) -> str:
    out = [f"**{tr(_DRAFT_TITLES.get(c.get('kind'), 'Letter drafted'))}**", ""]
    lines = [f"{tr('To:')} {_esc(c['recipient'])}" if c.get("recipient") else "",
             f"{tr('Subject:')} {_esc(c['subject'])}" if c.get("subject") else ""]
    out.append("  \n".join(x for x in lines if x))
    if c.get("preview"):
        out += ["", "> " + _esc(c["preview"])]
    missing = [str(m) for m in c.get("missing") or [] if m]
    if missing:
        out += ["", tr("Still missing on the sheet: {what}", what=_esc(", ".join(missing)))]
    return "\n".join(out).rstrip()


def _recipient_check(c) -> str:
    out = [f"**{tr('Address not known')}**", "",
           # In code type: Qt would make a link of a bare address, and this one is wrong.
           tr("Nobody has written to {address} yet.", address="`" + _esc(c.get("typed")).replace("`", "") + "`")]
    if any(isinstance(a, dict) and a.get("_href") for a in c.get("actions") or []):
        out += ["", tr("Did you mean:")]                  # the buttons below name the addresses
    elif c.get("suggestions"):
        out += ["", tr("Did you mean:") + " " + ", ".join(_esc(x) for x in c["suggestions"] if x)]
    else:
        out += ["", tr("Say or type the right address.")]
    return "\n".join(out)


def _whatsapp(c) -> str:
    """The draft as a block of its own, so Copy and Insert take just it."""
    text = str(c.get("text") or "").replace("`" * 3, "´´´").strip()
    if not text:
        return ""
    head = f"**{tr('WhatsApp drafted, not sent')}**" + (f" · {_esc(c['recipient'])}" if c.get("recipient") else "")
    out = [head, "", "```text", text, "```"]
    att = c.get("attachment") or {}
    if isinstance(att, dict) and att.get("filename"):
        out.append(f"{tr('Attachment:')} {_esc(att['filename'])}")
    return "\n".join(out)


def _photos(c) -> str:
    """Thumbnails, when the window has a picture and a link for each photo
    (it makes the thumbnails open the photo); else one line per photo."""
    photos = [p for p in c.get("photos") or [] if isinstance(p, dict)]
    if not photos:
        return ""
    shown = photos[:MAX_ROWS]
    if all(p.get("_thumb") and p.get("_href") for p in shown):
        # Qt's Markdown drops the link around a picture: the window links
        # each thumbnail to its photo after rendering (answer.py).
        # The alt text is one plain word: Qt inserts the picture once per
        # piece of it ("IMG\\_1.jpg" are three pieces, three pictures).
        pics = " ".join(f"![photo]({p['_thumb']})" for p in shown)
        more = f"\n\n{tr('… and {n} more', n=len(photos) - MAX_ROWS)}" if len(photos) > MAX_ROWS else ""
        return f"**{tr('Photos')}** ({len(photos)})\n\n{pics}{more}"

    def line(p):
        when = _date(p.get("taken_at"))
        name = _esc(p.get("original_name") or tr("(no title)"))
        if p.get("_href"):
            name = f"[{name}]({p['_href']})"
        return " · ".join(x for x in (name, f"{when:%d.%m.%Y}" if when else "") if x)
    return _rows(photos, line, tr("Photos"))


# Cards that list rows, and the field holding them. A bot often searches a
# few times for one answer ("Stromrechnung", then "Strom", then reads two
# documents): each search brought its own card, 22 documents in five cards
# (seen live 2026-11-23). Within one answer they show as one card per kind.
LISTS = {"events_found": "events", "tasks_found": "tasks", "contacts_found": "contacts", "contact_picker": "contacts",
         "documents_found": "documents", "bills_found": "bills", "photos_found": "photos"}


def _row_key(row: dict):
    for k in ("id", "doc_id", "uid", "event_id", "task_id", "contact_id", "bill_id"):
        if row.get(k) not in (None, ""):
            return (k, str(row[k]))
    return tuple(sorted((k, str(v)) for k, v in row.items() if not k.startswith("_") and k != "url"))


def merged(cards) -> list:
    """One card per kind of list, where the first one was: the rows of the
    later searches first (the bot narrows down), each row once."""
    out, at = [], {}
    for c in cards or []:
        field = LISTS.get(c.get("type")) if isinstance(c, dict) else None
        if not field:
            out.append(c)
            continue
        rows = [r for r in c.get(field) or [] if isinstance(r, dict)]
        if c["type"] in at:
            prev = out[at[c["type"]]]
            out[at[c["type"]]] = {**prev, field: rows + prev[field]}
        else:
            at[c["type"]] = len(out)
            out.append({**c, field: rows})
    for i in at.values():
        field = LISTS[out[i]["type"]]
        seen, rows = set(), []
        for r in out[i][field]:
            key = _row_key(r)
            if key not in seen:
                seen.add(key)
                rows.append(r)
        out[i] = {**out[i], field: rows}
    return out


def to_markdown(cards, today=None) -> str:
    """The cards this module knows, as Markdown blocks; "" for none."""
    today = today or dt.date.today()
    blocks = []
    for c in merged(cards):
        kind = c.get("type")
        if kind == "events_found":
            md = _rows(c.get("events"), _event, tr("Events"))
        elif kind == "tasks_found":
            md = _rows(c.get("tasks"), lambda t: _task(t, today), tr("Tasks"))
        elif kind == "contacts_found":
            md = _rows(c.get("contacts"), _contact, tr("Contacts"))
        elif kind == "contact_picker":
            md = _rows(c.get("contacts"), _contact, tr("Which one do you mean?"))
        elif kind == "documents_found":
            md = _rows(c.get("documents"), _document, tr("Documents"))
        elif kind == "bills_found":
            md = _rows(c.get("bills"), _bill, tr("Bills"))
        elif kind == "email_ready":
            md = _email(c)
        elif kind == "email_sent":
            md = _email_sent(c)
        elif kind == "done":
            md = _done(c)
        elif kind == "confirm":
            md = _confirm(c)
        elif kind == "attachments_found":
            md = _attachments(c)
        elif kind == "document_filed":
            md = _filed(c)
        elif kind == "writing_draft_created":
            md = _writing(c)
        elif kind == "email_recipient_check":
            md = _recipient_check(c)
        elif kind == "whatsapp_draft_created":
            md = _whatsapp(c)
        elif kind == "photos_found":
            md = _photos(c)
        else:
            md = ""
        if md:
            buttons = [f"[{_esc(a.get('label') or a.get('id') or '?')}]({a['_href']})"
                       for a in c.get("actions") or [] if isinstance(a, dict) and a.get("_href")]
            if buttons and not c.get("_done"):          # a closed card has nothing left to press
                md += "\n\n" + "\u2003".join(buttons)
            blocks.append(md)
    return "\n\n".join(blocks)
