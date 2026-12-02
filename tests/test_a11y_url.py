"""a11y_url.py: which source wins, and what is never done."""
import a11y_url


class FakeA11y(a11y_url._A11y):
    """The lookup logic of _A11y over a made-up accessibility tree."""

    def __init__(self, docs=(), entries=(), focused=False):
        self.end = float("inf")
        self.docs, self.entries, self.focused = list(docs), list(entries), focused
        self.calls = []

    def app_for_pid(self, pid):
        return ":1.7"

    def frame(self, app, title):
        return "/frame"

    def matches(self, dest, path, states, roles, count):
        if a11y_url.ROLE_ENTRY in roles:
            return [(":1.7", f"/entry{i}") for i in range(len(self.entries))]
        return [(":1.7", f"/doc{i}") for i in range(len(self.docs))]

    def state(self, dest, path):
        return (1 << a11y_url.STATE_FOCUSED) if self.focused and path.startswith("/entry") else 0

    def prop(self, dest, path, iface, name):
        assert name == "CharacterCount"
        return len(self.entries[int(path[-1])])

    def call(self, dest, path, iface, method, *args):
        self.calls.append(method)
        assert method not in ("GetAttributes", "GetRelationSet")     # would switch on Chromium web a11y
        if method == "GetAttributeValue":
            return [self.docs[int(path[-1])].get(args[0], "")]
        if method == "GetText":
            return [self.entries[int(path[-1])]]
        raise AssertionError(method)


def test_the_page_address_wins_over_the_address_bar():
    a = FakeA11y(docs=[{"URI": "https://github.com/ironcalc/IronCalc"}], entries=["github.com/ironcalc/IronCalc"])
    assert a.url(1, "t") == ("https://github.com/ironcalc/IronCalc", "document")


def test_firefox_names_it_docurl():
    assert FakeA11y(docs=[{"DocURL": "https://example.org/"}]).url(1, "t") == ("https://example.org/", "document")


def test_address_bar_when_the_browser_offers_no_page_tree():
    assert FakeA11y(entries=["github.com/ironcalc/IronCalc"]).url(1, "t") == ("github.com/ironcalc/IronCalc", "addressbar")


def test_address_bar_being_typed_in_is_not_an_address():
    assert FakeA11y(entries=["wie wird das wetter"], focused=True).url(1, "t") == ("", "")
    assert FakeA11y(entries=["wie wird das wetter"]).url(1, "t") == ("", "")     # a search, not an address


def test_only_browsers_are_asked():
    assert a11y_url.is_browser("brave") and a11y_url.is_browser("firefox") and a11y_url.is_browser("Chrome")
    assert not a11y_url.is_browser("thunderbird") and not a11y_url.is_browser("")


def test_failures_give_nothing(monkeypatch):
    class Broken:
        def __init__(self):
            raise RuntimeError("no accessibility bus")
    monkeypatch.setattr(a11y_url, "_A11y", Broken)
    monkeypatch.setattr(a11y_url, "_bus", None)
    assert a11y_url.browser_url(4242, "t") == ("", "")
    assert a11y_url.browser_url(None) == ("", "")
