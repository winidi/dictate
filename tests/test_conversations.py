"""The kept conversations with a bot (conversations.py)."""
import time

import conversations


CFG = {"history_days": 30}


def entry(conv_id="a1", question="Q?", prefix="", text="A.", now=None, **kw):
    conv = dict(id=conv_id, started="2026-12-01T05:00:00", backend="bot", question=question, app="brave",
                title="Shop - Brave", **kw)
    return conversations.make(conv, prefix, text, [{"role": "user", "content": question}], "resp_1", None, now=now)


def test_pictures_stay_out_and_file_links_point_at_the_file():
    messages = [{"role": "system", "content": "ctx"},
                {"role": "user", "content": [{"type": "text", "text": "What is this?"},
                                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}]}]
    e = conversations.make({"id": "x"}, "", "Look: ![photo](brepper:thumb/0) and [the file](brepper:view/0).",
                           messages, files=[{"url": "file:///home/u/a.pdf", "title": "a.pdf"}])
    assert e["messages"][1]["content"] == "What is this?\n[picture]"
    assert "base64" not in str(e) and "brepper:" not in e["text"]
    assert "(file:///home/u/a.pdf)" in e["text"]


def test_saved_again_replaces_it_and_the_newest_comes_first(tmp_path):
    path = tmp_path / "c.json"
    conversations.save(CFG, entry("a1", now=time.time() - 60), path)
    conversations.save(CFG, entry("b2", now=time.time() - 30), path)
    conversations.save(CFG, entry("a1", prefix="**Q?**\n\nA.\n\n---\n\n**More?**\n\n", text="B.", now=time.time()),
                       path)
    kept = conversations.load(CFG, path)
    assert [e["id"] for e in kept] == ["a1", "b2"] and kept[0]["turns"] == 2


def test_kept_as_long_as_the_history_and_not_at_all_when_it_is_off(tmp_path):
    path = tmp_path / "c.json"
    conversations.save(CFG, entry("old", now=time.time() - 40 * 86400), path)
    conversations.save(CFG, entry("new"), path)
    assert [e["id"] for e in conversations.load(CFG, path)] == ["new"]
    conversations.save({"history_days": 0}, entry("off"), path)
    assert [e["id"] for e in conversations.load(CFG, path)] == ["new"]
    assert conversations.load({"history_days": 0}, path) == [] and not path.exists()


def test_search_delete_and_clear(tmp_path):
    path = tmp_path / "c.json"
    conversations.save(CFG, entry("a1", question="Which disk?", text="The red one."), path)
    conversations.save(CFG, entry("b2", question="Which coach?", text="Carrie."), path)
    kept = conversations.load(CFG, path)
    assert [e["id"] for e in conversations.search(kept, "red disk")] == ["a1"]
    conversations.delete("a1", path)
    assert [e["id"] for e in conversations.load(CFG, path)] == ["b2"]
    conversations.clear(path)
    assert conversations.load(CFG, path) == []
