"""The phone's warning mount contract; behavior is exercised by the real browser fixture."""

from html.parser import HTMLParser
from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / "static"


class Mounts(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.parents = []
        self.login_ancestors = []
        self.scripts = []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-claude-login-header" in attrs:
            self.login_ancestors = list(self.parents)
        if tag == "script":
            self.scripts.append(attrs.get("src"))
        if tag not in {"meta", "link", "input", "br", "hr", "img", "source", "wbr"}:
            self.parents.append((tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.parents) - 1, -1, -1):
            if self.parents[index][0] == tag:
                del self.parents[index:]
                break


def test_phone_sources_share_one_explicit_warning_mount():
    mounts = Mounts((STATIC / "m.html").read_text())
    assert sum("data-phone-warning-stack" in attrs for _, attrs in mounts.login_ancestors) == 1
    assert sum("data-phone-warning-list" in attrs for _, attrs in mounts.login_ancestors) == 1
    assert any(attrs.get("id") == "m-top" for _, attrs in mounts.login_ancestors)


def test_stack_loader_is_additive_and_phone_only():
    phone = Mounts((STATIC / "m.html").read_text())
    desktop = Mounts((STATIC / "index.html").read_text())
    for asset in ["/claude-renewal.js", "/backup-warning.js", "/account-switch.js", "/phone-warning-stack.js"]:
        assert phone.scripts.count(asset) == 1
    assert "/phone-warning-stack.js" not in desktop.scripts
    assert "phone-warning-stack.css" not in (STATIC / "index.html").read_text()
    assert not any("data-phone-warning-list" in attrs for _, attrs in desktop.login_ancestors)


def test_warning_sources_do_not_depend_on_stack_state():
    # Deleting the presentation owner must not disable a warning's reading, grace period or action.
    for asset in ["claude-renewal.js", "backup-warning.js", "account-switch.js"]:
        source = (STATIC / asset).read_text()
        assert "phone-warning" not in source
