"""People's bots: the store, the Hermes profiles on this workstation, and the
"Bot…" window in the list of connected devices."""
import json

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication  # noqa: E402

import hermes_profiles  # noqa: E402
import person_bot  # noqa: E402
from server.people import PeopleStore  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakeHermes:
    """The hermes program as far as Brepper uses it: profile create, config get / set."""

    def __init__(self, home):
        self.home = home
        self.config = {"default": {"model": {"default": "qwen", "provider": "custom:local", "api_key": "own"},
                                   "custom_providers": [{"name": "local", "base_url": "http://127.0.0.1:8080/v1"}],
                                   "providers": {}, "mcp_servers": {"yorik": {"url": "owner's token"}}},
                       "anna": {"platform_toolsets": {"api_server": ["mcp-yorik", "web", "memory"]}},
                       "nokey": {}}
        self.calls = []

    def __call__(self, args, home, timeout=60):
        args = list(args)
        self.calls.append(args)
        profile = "default"
        if args[:1] == ["-p"]:
            profile, args = args[1], args[2:]
        if args[:2] == ["profile", "create"]:
            d = self.home / "profiles" / args[2]
            d.mkdir(parents=True)
            (d / "config.yaml").write_text("model: {}\n")
            self.config[args[2]] = {}
            return ""
        key = args[3] if args[:3] == ["config", "set", "--force"] else args[2]
        node = self.config.setdefault(profile, {})
        parts = key.split(".")
        if args[:2] == ["config", "get"]:
            for part in parts:
                node = node.get(part) if isinstance(node, dict) else None
            if node is None:
                raise hermes_profiles.HermesError(f"Config key not set: {key}")
            return json.dumps(node) + "\n"
        assert args[:3] == ["config", "set", "--force"]
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = json.loads(args[4])
        return ""


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    for name, key in (("anna", "anna-key"), ("nokey", "")):
        d = home / "profiles" / name
        d.mkdir(parents=True)
        (d / "config.yaml").write_text("model: {}\n")
        (d / ".env").write_text("BRAVE_SEARCH_API_KEY=x\n" + (f"API_SERVER_KEY={key}\n" if key else ""))
    (home / "profiles" / "Not A Profile").mkdir()
    fake = FakeHermes(home)
    monkeypatch.setattr(hermes_profiles, "_hermes", fake)
    monkeypatch.setattr(hermes_profiles, "program", lambda: "/usr/bin/hermes")
    return home


def test_profiles_with_their_own_key_become_connections(hermes):
    assert hermes_profiles.profiles(hermes) == ["anna"]
    e = hermes_profiles.connection("anna", "http://127.0.0.1:9000/v1", hermes)
    assert e == {"bot": "own", "url": "http://127.0.0.1:9000/p/anna/v1", "key": "anna-key", "model": "",
                 "label": "Hermes: anna"}
    assert hermes_profiles.profile_of(e) == "anna"
    # A bot address elsewhere says nothing about Hermes here: the usual address.
    assert hermes_profiles.base_of("https://bot.example.com/v1") == hermes_profiles.DEFAULT_BASE
    assert hermes_profiles.connection("nokey", "", hermes) is None
    assert hermes_profiles.suggest("Ben PC", ["anna", "ben"]) == "ben"
    assert hermes_profiles.suggest("Computer", ["anna", "ben"]) == ""


def test_the_store_keeps_a_person_and_follows_renames(tmp_path):
    s = PeopleStore(tmp_path / "people.json")
    assert s.get("Anna") == {"bot": "none"} and not s.has("Anna")       # nobody chose: no bot
    assert s.bot_for("Anna", {"bot_url": "http://owner/v1"}) is None
    s.set("Anna", {"bot": "own", "url": "http://x/p/anna/v1/", "key": "k"})
    assert s.get("Anna")["url"] == "http://x/p/anna/v1"
    s.rename("Anna", "Anna Laptop")
    assert s.get("Anna") == {"bot": "none"} and s.get("Anna Laptop")["key"] == "k"
    # Another process changed the file: read again.
    other = PeopleStore(tmp_path / "people.json")
    other.set("Anna Laptop", {"bot": "none"})
    assert s.bot_for("Anna Laptop", {"bot_url": "http://own/v1"}) is None
    s.set("Ben", {"bot": "workstation"})
    assert s.bot_for("Ben", {"bot_url": "http://own/v1", "bot_key": "o"})["key"] == "o"
    with pytest.raises(ValueError):
        s.set("Ben", {"bot": "own", "url": ""})


def test_the_window_offers_the_profile_named_like_the_person(app, tmp_path, hermes):
    store = PeopleStore(tmp_path / "people.json")
    cfg = {"bot_url": "http://127.0.0.1:8642/v1"}
    dlg = person_bot.PersonBotDialog("Anna Laptop", cfg, store, hermes_home=hermes)
    assert dlg.r_none.isChecked()                              # nothing set yet: no bot
    assert dlg.profile.currentData() == "anna"                 # "Anna Laptop" -> anna
    dlg.close()
    dlg = person_bot.PersonBotDialog("Anna", cfg, store, hermes_home=hermes)
    dlg.r_hermes.setChecked(True)
    dlg._save()
    saved = store.get("Anna")
    assert saved["url"] == "http://127.0.0.1:8642/p/anna/v1" and saved["key"] == "anna-key"
    assert person_bot.summary(saved).endswith("anna")
    # Opened again it shows the profile; "No bot" saves none.
    again = person_bot.PersonBotDialog("Anna", cfg, store, hermes_home=hermes)
    assert again.r_hermes.isChecked()
    again.r_none.setChecked(True)
    again._save()
    assert store.get("Anna") == {"bot": "none"}
    # An own connection needs an address.
    own = person_bot.PersonBotDialog("Ben", cfg, store, hermes_home=hermes)
    own.r_own.setChecked(True)
    own._save()
    assert own.result() == 0 and not store.has("Ben")
    for d in (dlg, again, own):
        d.deleteLater()


def test_a_profile_that_reaches_the_whole_computer_is_locked_before_anyone_gets_it(app, tmp_path, hermes):
    """Left as Hermes makes it, a profile has every tool through the API
    (terminal, files): it would read the owner's files. Not for others."""
    fake = hermes_profiles._hermes
    fake.config["anna"] = {"mcp_servers": {"yorik": {}}}                    # nothing set: every tool
    assert hermes_profiles.wide_tools("anna", hermes) == ["all"]
    store = PeopleStore(tmp_path / "people.json")
    dlg = person_bot.PersonBotDialog("Anna", {"bot_url": "http://127.0.0.1:8642/v1"}, store, hermes_home=hermes)
    dlg.r_hermes.setChecked(True)
    dlg._save()
    assert not store.has("Anna") and dlg.lock_btn.isVisibleTo(dlg) and "anna" in dlg.status.text()
    dlg.lock_btn.click()
    assert fake.config["anna"]["platform_toolsets"]["api_server"] == [
        "mcp-yorik", "web", "memory", "session_search", "skills", "todo"]
    dlg._save()
    assert store.get("Anna")["url"].endswith("/p/anna/v1")

    # Some tools set, a few of them reaching out: those go, the rest stays.
    fake.config["anna"]["platform_toolsets"]["api_server"] = ["web", "terminal", "file", "vision", "mcp-yorik"]
    assert hermes_profiles.wide_tools("anna", hermes) == ["terminal", "file", "vision"]
    assert hermes_profiles.lock("anna", hermes) == ["web", "mcp-yorik"]
    # A connection elsewhere is not a profile here: nothing to check.
    assert dlg._contained({"bot": "own", "url": "https://bot.example.com/p/anna/v1"})
    dlg.deleteLater()


def test_a_new_profile_gets_its_own_key_the_owners_model_and_nothing_else(app, tmp_path, hermes, monkeypatch):
    fake = hermes_profiles._hermes
    store = PeopleStore(tmp_path / "people.json")
    dlg = person_bot.PersonBotDialog("Ben Laptop", {"bot_url": "http://127.0.0.1:8642/v1"}, store,
                                     hermes_home=hermes)
    monkeypatch.setattr(person_bot.QInputDialog, "getText", lambda *a, **kw: (kw.get("text", ""), True))
    dlg._new_profile()
    ben = fake.config["ben"]
    assert ben["model"]["default"] == "qwen" and ben["custom_providers"][0]["name"] == "local"
    assert ben["platform_toolsets"]["api_server"] == list(hermes_profiles.LOCKED_TOOLSETS)
    assert "mcp_servers" not in ben                                        # not the owner's Yorik
    key = hermes_profiles.api_key("ben", hermes)
    assert len(key) > 30 and key != "anna-key"
    assert dlg.profile.currentData() == "ben" and dlg.r_hermes.isChecked()
    dlg._save()
    assert store.get("Ben Laptop")["key"] == key
    with pytest.raises(hermes_profiles.HermesError):
        hermes_profiles.create("ben", hermes)                               # there already
    with pytest.raises(hermes_profiles.HermesError):
        hermes_profiles.create("Not ok", hermes)
    dlg.deleteLater()
