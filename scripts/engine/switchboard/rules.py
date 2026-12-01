"""The Switchboard's rules file (spec [ap:VXED27] §12, P5, P7): ``config/switchboard_rules.toml``, read only here.

What a caller learns: ``load(path=None) → Rules`` (``OC_SWITCHBOARD_RULES`` names another file, for tests);
``rules.for_kind(kind)`` the rules a journal kind triggers; ``rules.text(name, **blanks)`` a fixed text with its
blanks ``‹…›`` filled. A rule naming an event kind, a check, an action or a text that does not exist refuses to load
with ``RulesError``, loudly: a typing mistake never becomes a silent rule.

What it hides: the TOML, the closed lists it checks against (the journal's ``EVENT_KINDS``, ``checks.CHECKS``,
``actions.ACTIONS``) and the duration grammar (``5m``, ``90s``, ``2h``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tomllib

from ..store import EVENT_KINDS
from .actions import ACTIONS
from .checks import CHECKS

RULES_ENV = "OC_SWITCHBOARD_RULES"
DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "switchboard_rules.toml"
NEEDS = ("commitment",)
ON_FAIL = ("wake_owner",)
TELL = ("digest",)
HOLD = ("landing",)
ESCALATE = ("manager",)
FIELDS = {"when", "watch", "needs", "require", "do", "on_fail", "fail_text", "tell", "text", "hold", "every",
          "escalate"}
_BLANK = re.compile(r"‹([a-z_]+)›")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)([smh])$")


class RulesError(ValueError):
    """The rules file names something that does not exist, or is not well formed: nothing loads."""


@dataclass(frozen=True)
class Rule:
    name: str
    when: tuple
    do: str
    require: tuple = ()
    watch: bool = False
    needs: str | None = None
    on_fail: str | None = None
    fail_text: str | None = None
    tell: str | None = None
    text: str | None = None
    hold: str | None = None
    every: float | None = None
    escalate: str | None = None


@dataclass(frozen=True)
class Rules:
    rules: dict = field(default_factory=dict)      # name → Rule, in the file's order
    texts: dict = field(default_factory=dict)      # name → template

    def for_kind(self, kind: str) -> list:
        return [r for r in self.rules.values() if kind in r.when]

    def text(self, name: str, **blanks) -> str:
        """The template ``name`` with each ``‹blank›`` filled (an unfilled blank reads ``?``)."""
        return _BLANK.sub(lambda m: str(blanks.get(m.group(1), "?")), self.texts[name])


def seconds(value) -> float:
    """A duration (``5m``, ``90s``, ``2h``) in seconds."""
    m = _DURATION.match(str(value or "").strip())
    if not m:
        raise RulesError(f"{value!r} is not a duration (like 90s, 5m, 2h)")
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]


def _one_of(rule: str, key: str, value, allowed) -> None:
    if value is not None and value not in allowed:
        raise RulesError(f"rule {rule!r}: {key} = {value!r} does not exist (one of: {', '.join(allowed)})")


# @beacon[
#   id=engine-sb@load_rules,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Loads config/switchboard_rules.toml (spec VXED27 §12, P7): [rule.*] recipes (when, watch, needs, require, do, on_fail, tell, text, hold, every, escalate) and [text.*] templates; a rule naming an event kind, check, action, text or field that does not exist refuses to load with RulesError, loudly.,
# ]
def load(path: str | os.PathLike | None = None) -> Rules:
    """The rules file, validated against the closed lists; any unknown name refuses the whole file."""
    path = Path(path or os.environ.get(RULES_ENV) or DEFAULT_PATH)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise RulesError(f"the Switchboard's rules file {path} cannot be read: {error}") from None
    unknown = sorted(set(data) - {"rule", "text"})
    if unknown:
        raise RulesError(f"{path}: unknown section(s) {', '.join(unknown)} (only [rule.*] and [text.*])")
    texts = {}
    for name, body in (data.get("text") or {}).items():
        if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not body["text"].strip():
            raise RulesError(f"text {name!r} has no text = \"…\"")
        texts[name] = body["text"]
    rules = {}
    for name, body in (data.get("rule") or {}).items():
        if not isinstance(body, dict):
            raise RulesError(f"rule {name!r} is not a table")
        extra = sorted(set(body) - FIELDS)
        if extra:
            raise RulesError(f"rule {name!r}: unknown field(s) {', '.join(extra)}")
        when = body.get("when")
        when = (when,) if isinstance(when, str) else tuple(when or ())
        if not when:
            raise RulesError(f"rule {name!r} has no when")
        for kind in when:
            _one_of(name, "when", kind, EVENT_KINDS)
        if body.get("do") is None:
            raise RulesError(f"rule {name!r} has no do")
        _one_of(name, "do", body.get("do"), ACTIONS)
        require = tuple(body.get("require") or ())
        for check in require:
            _one_of(name, "require", check, tuple(CHECKS))
        _one_of(name, "needs", body.get("needs"), NEEDS)
        _one_of(name, "on_fail", body.get("on_fail"), ON_FAIL)
        _one_of(name, "tell", body.get("tell"), TELL)
        _one_of(name, "hold", body.get("hold"), HOLD)
        _one_of(name, "escalate", body.get("escalate"), ESCALATE)
        for key in ("text", "fail_text"):
            if body.get(key) is not None and body[key] not in texts:
                raise RulesError(f"rule {name!r}: {key} = {body[key]!r} names no [text.*]")
        rules[name] = Rule(name, when, body["do"], require, bool(body.get("watch")), body.get("needs"),
                           body.get("on_fail"), body.get("fail_text"), body.get("tell"), body.get("text"),
                           body.get("hold"), seconds(body["every"]) if body.get("every") is not None else None,
                           body.get("escalate"))
    return Rules(rules, texts)
