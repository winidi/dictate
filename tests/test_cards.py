"""cards.py: what the bot's tools found, as Markdown under the answer."""
import datetime as dt

import cards

TODAY = dt.date(2026, 11, 19)


def test_events_tasks_and_an_email_become_readable_blocks():
    md = cards.to_markdown([
        {"type": "events_found", "events": [
            {"title": "Sprechstunde", "starts_at": "2026-11-19T09:00:00", "ends_at": "2026-11-19T10:00:00"},
            {"title": "Training", "starts_at": "2026-11-19T15:30:00", "ends_at": "2026-11-19T17:15:00", "who": "Anna"},
            {"title": "Urlaub", "starts_at": "2026-11-21T00:00:00", "all_day": True}]},
        {"type": "tasks_found", "tasks": [{"title": "Briefe versenden", "due_date": "2026-10-04"},
                                          {"title": "Ohne Datum"}]},
        {"type": "email_ready", "to": "nina@example.com", "subject": "Danke", "preview": "Hallo Nina, *danke*",
         "attachment_filenames": ["Angebot.pdf"]},
        {"type": "pipeline_ready", "steps": []},          # unknown: left out
    ], today=TODAY)
    assert "**Events** (3)" in md and "- Thu 19.11., 09:00–10:00 · Sprechstunde" in md
    assert "Training · Anna" in md and "Sat 21.11., all day · Urlaub" in md
    assert "Briefe versenden · due Sun 04.10. · **overdue**" in md and "- Ohne Datum" in md
    assert "**Email prepared, not sent**" in md and "nina@example.com" in md and "Angebot.pdf" in md
    assert r"\*danke\*" in md                          # the bot's data cannot format the window
    assert "pipeline" not in md


def test_long_lists_are_cut_and_nothing_known_gives_nothing():
    many = {"type": "contacts_found", "contacts": [{"display_name": f"P{i}", "phones": ["0151"]}
                                                   for i in range(20)]}
    md = cards.to_markdown([many], today=TODAY)
    assert md.count("\n- P") == cards.MAX_ROWS and "… and 8 more" in md and "P0 · 0151" in md
    assert cards.to_markdown([{"type": "navigate"}, {"type": "events_found", "events": []}]) == ""


def test_a_card_shows_the_buttons_it_brings_once_the_window_linked_them():
    card = {"type": "email_ready", "to": "a@example.com", "subject": "S",
            "actions": [{"id": "send", "label": "Senden", "say": "Ja, senden."}, {"id": "x", "label": "Ohne Satz"}]}
    assert "Senden" not in cards.to_markdown([card], today=TODAY)          # no link yet: no button
    card["actions"][0]["_href"] = "brepper:say/0"
    md = cards.to_markdown([card], today=TODAY)
    assert "[Senden](brepper:say/0)" in md and "Ohne Satz" not in md


def test_an_emails_files_and_a_filed_document_show_with_a_view_button():
    link = "https://home.example.ts.net/api/file-links/abc.def"
    files = {"type": "attachments_found", "subject": "Payment received",
             "attachments": [{"filename": "Invoice.pdf", "size_bytes": 48_000}, {"filename": "Receipt.pdf"}],
             "actions": [{"id": "v1", "label": "View: Invoice.pdf", "url": link}]}
    md = cards.to_markdown([files], today=TODAY)
    assert "**Attachments** (2) · Payment received" in md and "48 KB" in md    # no link yet: the files as rows
    files["actions"][0]["_href"] = link
    md = cards.to_markdown([files], today=TODAY)
    assert f"[View: Invoice.pdf]({link})" in md and "48 KB" not in md          # the buttons name the files
    filed = {"type": "document_filed", "filename": "Invoice.pdf", "visibility": "private",
             "actions": [{"id": "v", "label": "View", "url": link, "_href": link}]}
    md = cards.to_markdown([filed], today=TODAY)
    assert "**Filed in Paperless**" in md and "Invoice.pdf · visible to only you" in md and f"[View]({link})" in md


def test_only_web_links_may_be_opened_from_a_card():
    assert cards.openable("https://home.example.ts.net/api/file-links/a.b")
    assert cards.openable("http://127.0.0.1:8000/api/file-links/a.b")
    for bad in ("file:///home/me/.ssh/id_rsa", "javascript:alert(1)", "https://x/a) [b](c", "", None):
        assert not cards.openable(bad)


def test_a_found_document_with_a_link_is_clickable_by_its_title():
    md = cards.to_markdown([{"type": "documents_found", "documents": [
        {"title": "Invoice [2024]", "created": "2024-06-25", "_href": "brepper:view/0"},
        {"title": "Lease"}]}])
    assert "[Invoice \\[2024\\]](brepper:view/0) · 25.06.2024" in md
    assert "- Lease" in md
    assert cards.label_name("Anzeigen: Invoice.pdf") == "Invoice.pdf" and cards.label_name("View") == ""


def test_drafts_say_what_was_written_and_what_is_missing():
    md = cards.to_markdown([{"type": "writing_draft_created", "kind": "invoice", "recipient": "Muster GmbH",
                             "subject": "Rechnung", "preview": "3 Positionen · 119,00 €", "missing": ["Adresse"],
                             "actions": [{"label": "Anzeigen: Rechnung.pdf", "_href": "brepper:view/0"}]}])
    assert "Muster GmbH" in md and "119,00" in md and "Adresse" in md
    assert "[Anzeigen: Rechnung.pdf](brepper:view/0)" in md


def test_a_whatsapp_draft_is_a_block_of_its_own():
    md = cards.to_markdown([{"type": "whatsapp_draft_created", "recipient": "Anna",
                             "text": "Passt Freitag um 15 Uhr?\n```rm -rf```"}])
    assert "```text\nPasst Freitag um 15 Uhr?" in md
    assert md.count("```") == 2                     # a fence in the text cannot end the block


def test_photos_are_thumbnails_only_when_all_of_them_can_be():
    rows = [{"original_name": "IMG_1.jpg", "taken_at": "2026-07-01T10:00:00", "_href": "brepper:view/0",
             "_thumb": "brepper:thumb/0"}]
    assert "![photo](brepper:thumb/0)" in cards.to_markdown([{"type": "photos_found", "photos": rows}])
    rows.append({"original_name": "IMG_2.jpg", "taken_at": "2026-07-02"})
    md = cards.to_markdown([{"type": "photos_found", "photos": rows}])
    assert "thumb" not in md and "[IMG\\_1.jpg](brepper:view/0) · 01.07.2026" in md and "IMG\\_2.jpg · 02.07.2026" in md


def test_the_searches_of_one_answer_show_as_one_card_each_row_once():
    """Bots search a few times for one answer: five cards with 22 documents
    for one electricity bill (2026-11-23)."""
    found = [
        {"type": "documents_found", "documents": [{"doc_id": 1, "title": "Strom 2018"},
                                                  {"doc_id": 2, "title": "Gas 2019"}]},
        {"type": "bills_found", "bills": [{"id": 9, "vendor": "Stadtwerke"}]},
        {"type": "documents_found", "documents": [{"doc_id": 3, "title": "Strom 2019"},
                                                  {"doc_id": 1, "title": "Strom 2018"}]},
        {"type": "documents_found", "documents": [{"doc_id": 3, "title": "Strom 2019"}]},
    ]
    md = cards.to_markdown(found)
    assert md.count("**Documents**") == 1 and md.count("**Bills**") == 1
    assert md.count("Strom 2019") == 1 and md.count("Strom 2018") == 1 and "Gas 2019" in md
    assert md.index("Strom 2019") < md.index("Strom 2018") < md.index("Gas 2019")   # the later searches first
    assert md.index("Documents") < md.index("Bills")                                # where the first one was
    assert found[0]["documents"][0]["doc_id"] == 1 and len(found[0]["documents"]) == 2   # nothing changed in place
