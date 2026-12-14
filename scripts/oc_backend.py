#!/usr/bin/env python3
r"""oc_backend.py — which backend runs a session, and the Claude host the Claude side talks to (overnight build U1a).

ROUTING (decision D1, build plan [ap:0OP1FK]). An agent or model whose provider is `anthropic` runs on CLAUDE CODE
(Dan's Max subscription) through the local headless host; every other provider runs on OPENCODE, including
`openrouter/anthropic/…` (the `-or` twins are the per-row "Claude through OpenCode" choice). One global emergency
switch sends anthropic/* back to OpenCode (Anthropic API billing): `"claude_backend": "opencode"` in
scripts/.oc_config.json, or env OC_CLAUDE_BACKEND=opencode (env wins). It is printed loudly whenever it changes a route.
An agent whose catalog entry says `backend: claude-code` exists only for Claude Code: the switch refuses it loudly
instead of sending it to OpenCode, where it is not installed.
Host-only aliases in config/agents.toml route first, without installing an OpenCode agent or provider.
Only explicit agy- handles select Antigravity; native UUIDs never become host ids by inference.

IDS. A Claude session's id is `cc-<uuid>`, the host's execution id. `resolve_claude_id` accepts the exact id, a bare
canonical UUID, or `cc-` plus a unique prefix of at least 8 hex characters among the host's records — nothing fuzzy.
Never pass a Claude id through OpenCode's resolve_sid (it turns bare hex into `ses_…` and corrects near misses);
`is_claude_handle` tells the two apart. Bare hex stays OpenCode's.

HOST. One host per user (scripts/claude_host.sh; socket /tmp/opencode/cc-<uid>/host.sock). OC_CLAUDE_HOST_SOCKET points
the scripts at another one (tests, an isolated smoke host). `connect()` checks health and refuses loudly when the host
is absent (exit 8) or predates the seat interface (it needs Dan's guarded host restart). It never starts a host.

QUOTA (decision D5, extra-usage ruling [ap:6932VR]). Max quota is shared with Dan's own Manager. A new seat needs
seven-day utilization below 0.97 OR enabled extra usage with monthly spending room. Current provider credit/spend
exhaustion stops paid work; prepaid balance is not inferred from the monthly cap. Subscription follow-ups only warn
on weekly quota (Dan, Manager-Session-185). Paid subscription overage itself is not a refusal. A rate-limit
status this code does not know warns and passes. At most 5 seats (roles worker · helper · base) may be busy at once
(Dan's ruling), else exit 7. Thresholds: .oc_config.json `claude_quota_seven_day` · `claude_max_seats`, or env
OC_CLAUDE_QUOTA_SEVEN_DAY · OC_CLAUDE_MAX_SEATS (env wins).

ACCOUNT. The quota belongs to the account the next launch will use. Annual work pairs the exact admission with
same-revision, same-generation native evidence and reads the same monthly-first meter as usage. The stored lane
keeps its account identity rules (`claude_headless.accounts`: label, epoch and a stable identity, never the token).
A host record names the account its generation ran under; a frame naming another account is ignored. A legacy frame with no account
at all counts only for the untouched default login (selector epoch 0, `~/.claude`), and then only when it was recorded
after that login's credential file was written — the older account-switch cutoff. Nothing left to count means the
quota is unknown, which warns and never blocks. Every printed quota line names the account it belongs to. An explicit
read (`oc.sh usage --account ‹label›`) resolves the label through the live native logins (`account_for_label`) and
reads only that account; it never consults or changes the selection.

EXIT CODES (shared with oc_claude): 0 done · 1 error · 2 still running (call again) · 3 follow-up refused at/past the
seat's context target · 4 needs attention (an escalation, a failed recovery, a launch that never became ready) ·
5 UNKNOWN (ownership or the host unreachable: never "done") · 6 Max quota high · 7 seat cap reached · 8 no Claude host ·
9 a Manager's doorbell handed over to a newer Manager (oc_doorbell; `wait` only, either backend).
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# The role registries are config/seat_roles.toml read by seat_roles (one authority, no copy here): SEAT_ROLES is what
# the concurrency cap counts, LAUNCH_ROLES what a script may start (Managers are the pane's, never a script's).
from seat_roles import LAUNCH_ROLES, SEAT_ROLES, excluded_from_cap_fork_sources  # noqa: E402

import agent_catalog
import model_catalog

REPO = HERE.parent
CONFIG_PATH = HERE / ".oc_config.json"          # the same file oc_common.load_config reads
DEFAULT_SOCKET = Path(f"/tmp/opencode/cc-{os.getuid()}/host.sock")   # = claude_headless.host.SOCKET_PATH
SOCKET_ENV = "OC_CLAUDE_HOST_SOCKET"
BACKEND_ENV = "OC_CLAUDE_BACKEND"
SEAT_INTERFACE = 1                               # the host health field `seat_interface` this code needs
HOST_START = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start"

EXIT_DONE, EXIT_ERROR, EXIT_RUNNING, EXIT_CONTEXT = 0, 1, 2, 3
EXIT_ATTENTION, EXIT_UNKNOWN, EXIT_QUOTA, EXIT_CAP, EXIT_NO_HOST = 4, 5, 6, 7, 8
EXIT_HANDED_OVER = 9   # a Manager's doorbell closed by (or refused for) a newer Manager conversation: oc_doorbell

DEFAULTS = {"claude_quota_seven_day": 0.97, "claude_max_seats": 5}
THRESHOLD_ENV = {"claude_quota_seven_day": "OC_CLAUDE_QUOTA_SEVEN_DAY",
                 "claude_max_seats": "OC_CLAUDE_MAX_SEATS"}

# The Claude quota guard's refusals (exit 6 quota, exit 7 seat cap), one JSON line each, for the
# usage database's refusals table (usage_db_refusals.ingest_guard_journal). A refusal happened;
# if the journal write fails the refusal still raises — the journal is evidence, never a gate.
GUARD_JOURNAL = (Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
                 / "opencode-companion" / "seat-refusals.jsonl")


def journal_guard_refusal(reason: str, detail: str, *, role: str = None, account: dict | None = None,
                          follow_up: bool = False, busy_seats: int = None) -> None:
    """Append one Claude quota-guard refusal (exit 6 `quota`, exit 7 `seat_cap`) to the journal."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return  # the suite's refusal tests must not write the real journal; tests patch this function instead
    try:
        GUARD_JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        entry = {"ts": time.time(), "kind": "claude_guard", "reason": reason, "detail": detail, "role": role,
                 "account": (account or {}).get("label"), "follow_up": bool(follow_up)}
        if busy_seats is not None:
            entry["busy_seats"] = busy_seats
        with GUARD_JOURNAL.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - evidence, never a gate: a failed write must not mask the refusal
        pass

# The Claude login a reading belongs to: the selector's label, its config directory (None = the default ~/.claude with
# CLAUDE_CONFIG_DIR unset), the switch epoch and a stable identity hash of the account behind the login (never a token).
# A published reading carries label/epoch/identity only; the config directory stays internal (the browser sends and
# receives labels, never paths).
ACCOUNT_KEYS = ("label", "epoch", "identity")
DEFAULT_ACCOUNT = {"label": "default", "config_dir": None, "epoch": 0, "identity": None}
# A host record's account: a per-frame marker when the host ever writes one, else the generation's account.
FRAME_ACCOUNT_KEYS = ("last_rate_limit_account", "account")

_CANONICAL = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_AP = re.compile(r"\[ap:([A-Za-z0-9]+)\]")


class SeatError(Exception):
    """A loud refusal or failure with its exit code (see EXIT CODES). `lost` marks an IPC call whose outcome is unknown
    (the request may have reached the host): query the receipt, never repeat it. `code` / `error` preserve the host's
    or local adapter's canonical Contract C error object; optional `backend` lets callers identify backend-pinned
    refusals without matching error prose."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR, *, lost: bool = False,
                 code: str | None = None, error: dict | None = None, backend: str | None = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.lost = lost
        self.backend = backend
        from claude_headless.errors import OPERATION_FAILED, error_object
        if isinstance(error, dict):
            self.error = error_object(error.get("code") or code or OPERATION_FAILED,
                                      error.get("message") if isinstance(error.get("message"), str) else str(message),
                                      error.get("extra"))
            self.code = self.error["code"]
            self.extra = self.error["extra"]
        elif isinstance(code, str) and code:
            self.code = code
            self.extra = {}
            self.error = error_object(code, str(message))
        else:
            self.code = None
            self.extra = {}
            self.error = None


class ClaudeOnlyBackendError(SeatError):
    """An agent pinned to `backend: claude-code` refused when the Claude backend switch sends anthropic/* to OpenCode."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message, exit_code, code="claude_only_backend", backend="claude")


class _ReaderGap(Exception):
    """The host's Reader did not run this read (``ReaderUnavailable``): never a SeatError, never a possible write."""


class SeatBusy(SeatError):
    """The host refused an only-if-idle Send before writing anything (its typed SendBusy: contract [ap:547BDB] §5):
    nothing was delivered, exit 4. `reason` is the host's word: own_turn, pending_input, wake_due or retry."""

    def __init__(self, message: str, reason: str, *, error: dict | None = None):
        from claude_headless.errors import SEND_BUSY, error_object
        err = error if isinstance(error, dict) else error_object(SEND_BUSY, message, {"reason": reason})
        super().__init__(message, EXIT_ATTENTION, code=SEND_BUSY, error=err)
        self.reason = reason


def report(error: SeatError, stream=None) -> int:
    """Print a SeatError the way the scripts do and return its exit code (for a script's main)."""
    print(str(error), file=stream or sys.stderr, flush=True)
    return error.exit_code


def composition_warnings(composed: dict) -> None:
    """Print a composed Claude prompt's warnings (claude_headless.seat_prompt). DOCTRINE DRIFT goes to stderr, loudly:
    the launch goes ahead with that one passage in its OpenCode wording, and the seat's `prompt_drift` label keeps the
    record; residual OpenCode-only text is a note on stdout, as before."""
    drift = set(composed.get("drift") or [])
    for warning in composed.get("warnings") or []:
        print(f"⚠️  {warning}", file=sys.stderr if warning in drift else sys.stdout, flush=True)


def ap_core(handle: str | None) -> str | None:
    m = _AP.search(handle or "")
    return m.group(1) if m else None


def same_socket(a: str | None, b: str | None) -> bool:
    """Two socket handles name the same node: equal AP cores, else equal text."""
    if not a or not b:
        return False
    return (ap_core(a) or a.strip()) == (ap_core(b) or b.strip())


# ------------------------------------------------------------------------------------ settings

# @beacon[
#   id=oc-backend@load_settings,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read Claude routing switch and quota/cap thresholds from scripts/.oc_config.json (live claude_max_seats=50), overridden by env (OC_CLAUDE_MAX_SEATS, OC_CLAUDE_QUOTA_SEVEN_DAY, OC_CLAUDE_BACKEND) and falling back to hardcoded DEFAULTS (claude_max_seats=5, claude_quota_seven_day=0.97).,
# ]
def load_settings(config: dict | None = None, environ: dict | None = None) -> dict:
    """The routing switch and the quota thresholds: .oc_config.json, overridden by the environment."""
    env = os.environ if environ is None else environ
    if config is None:
        config = {}
        if CONFIG_PATH.exists():
            try:
                config = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")) or {}
            except (OSError, ValueError) as e:
                raise SeatError(f"❌ {CONFIG_PATH} is unreadable ({e}); fix it before routing a Claude seat")
    settings = {}
    for key, default in DEFAULTS.items():
        raw = env.get(THRESHOLD_ENV[key]) if env.get(THRESHOLD_ENV[key]) not in (None, "") else config.get(key)
        value = default if raw in (None, "") else raw
        try:
            value = int(value) if key == "claude_max_seats" else float(value)
        except (TypeError, ValueError):
            raise SeatError(f"❌ {key} = {raw!r} is not a number") from None
        if key == "claude_max_seats":
            if value < 0:
                raise SeatError(f"❌ {key} = {value}: a seat count, 0 or more")
        elif not (math.isfinite(value) and 0 < value <= 1):
            raise SeatError(f"❌ {key} = {value}: a utilization fraction above 0 and at most 1")
        settings[key] = value
    switch, source = None, None
    if env.get(BACKEND_ENV):
        switch, source = env[BACKEND_ENV], f"env {BACKEND_ENV}"
    elif config.get("claude_backend"):
        switch, source = config["claude_backend"], f"{CONFIG_PATH.name} claude_backend"
    if switch is not None:
        switch = str(switch).strip().lower()
        if switch in ("claude", "claude-code", "claude_code"):
            switch = "claude"
        elif switch != "opencode":
            raise SeatError(f"❌ {source} = {switch!r}: use 'opencode' (send anthropic/* to OpenCode) or 'claude-code'")
    settings["claude_backend"] = switch or "claude"
    settings["claude_backend_source"] = source
    return settings


# ------------------------------------------------------------------------------------ routing (D1)

# @beacon[
#   id=oc-backend@agent_front_matter,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Projects exactly model and backend from agent_catalog.get_agent, preserving model effort and backend pins; raises SeatError on invalid or unknown agent names without reading Markdown frontmatter.,
# ]
def agent_front_matter(agent: str) -> dict:
    """Project the catalog's routing fields as {"model": "p/m#v" | None, "backend": …}."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", agent or ""):
        raise SeatError(f"❌ {agent!r} is not an agent name")
    spec = agent_catalog.get_agent(agent)
    if spec is None:
        raise SeatError(f"❌ no registered agent {agent!r} — give --model, or use a registered agent name "
                        "(CAST [ap:DDXU5A])")
    return {"model": spec.model_ref, "backend": spec.backend}


def model_parts(spec: str | dict) -> dict:
    """'provider/model[#variant]' or {providerID, id[, variant]} → {"provider", "model", "variant"}."""
    if isinstance(spec, dict):
        provider, model, variant = spec.get("providerID"), spec.get("id"), spec.get("variant")
    else:
        base, _, variant = str(spec).strip().partition("#")
        provider, sep, model = base.partition("/")
        if not sep:
            provider, model = None, None
    if not provider or not model:
        raise SeatError(f"❌ model must be provider/model[#variant], got {spec!r}")
    return {"provider": provider, "model": model, "variant": variant or None}


_announced: set = set()


# @beacon[
#   id=oc-backend@native_quick_workers,
#   slice_labels=opc-basic,opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Project host-only Antigravity aliases through agent_catalog.native_quick_workers_projection with the exact eight legacy keys, bare model ids and catalog context references; these entries are not installed provider routes or dispatched agents.,
# ]
def native_quick_workers() -> dict:
    """The shared native quick alias registry, including its unmetered family descriptions."""
    return agent_catalog.native_quick_workers_projection()


def native_quick_worker(agent: str | None) -> dict | None:
    """A host-only quick alias, not an installed agent or provider route."""
    if not agent or "/" in agent:
        return None
    definitions = native_quick_workers()
    choice = definitions.get(agent)
    return dict(choice) if choice is not None else None


def is_agy_handle(handle: str | None) -> bool:
    """Only an explicit agy- host handle; a bare native UUID is never guessed."""
    return str(handle or "").strip().strip("`'\"").startswith("agy-")


def _antigravity_entries() -> list[tuple[str, dict]]:
    """Project native pairs with the catalog launch default first, independent of agent ordering."""
    entries = [(alias, entry) for alias, entry in native_quick_workers().items()
               if isinstance(entry, dict) and entry.get("backend") == "antigravity" and entry.get("model")]
    default = model_catalog.antigravity_launch_descriptor()["launch_default"]
    return sorted(entries, key=lambda pair: not (
        pair[1]["model"] == default["model"] and pair[1].get("effort") == default["effort"]))


# @beacon[
#   id=oc-backend@backend_for,
#   slice_labels=opc-basic,opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Route catalog-projected native quick aliases first and registered Antigravity provider references to antigravity; preserve agent_catalog backend pins, anthropic to Claude and all other provider routes to OpenCode with the existing loud Claude backend switch and D6 isolation.,
# ]
def backend_for(agent_or_model: str | dict, *, settings: dict | None = None, announce: bool = True,
                stream=None) -> str:
    """'antigravity', 'claude' or 'opencode' for a host alias, agent or provider/model reference.
    An agent without a catalog model cannot be routed (pass its model ref instead). The Claude settings (the
    switch) are read only for an anthropic/* route, so an OpenCode or Antigravity route never depends on them."""
    if isinstance(agent_or_model, str) and (native := native_quick_worker(agent_or_model)):
        return native["backend"]
    pinned = None
    if isinstance(agent_or_model, dict) or "/" in str(agent_or_model):
        parts = model_parts(agent_or_model)
        provider, model = parts["provider"], parts["model"]
        label = agent_or_model if isinstance(agent_or_model, str) else f"{provider}/{agent_or_model.get('id')}"
    else:
        fields = agent_front_matter(str(agent_or_model))
        if not fields["model"]:
            raise SeatError(f"❌ agent {agent_or_model} has no `model:` line: route it by the model you pass (--model)",
                            code="missing_model")
        parts = model_parts(fields["model"])
        provider, model = parts["provider"], parts["model"]
        pinned = (fields["backend"] or "").lower() or None
        label = f"{agent_or_model} ({fields['model']})"
    if pinned == "opencode":
        return "opencode"
    if provider == "antigravity":
        if pinned in ("claude-code", "claude"):
            raise SeatError(f"❌ {label}: `backend: claude-code` but its model is not anthropic/*; fix the agent file")
        known = {entry["model"] for _, entry in _antigravity_entries()}
        if model in known:
            return "antigravity"
        raise SeatError(f"❌ {label}: unsupported antigravity model {model!r} "
                        f"(supported: {', '.join(sorted(known)) or 'none'})")
    if provider != "anthropic":
        if pinned in ("claude-code", "claude"):
            raise SeatError(f"❌ {label}: `backend: claude-code` but its model is not anthropic/*; fix the agent file",
                            code="backend_mismatch", backend="claude")
        return "opencode"
    settings = load_settings() if settings is None else settings
    if settings["claude_backend"] == "opencode":
        if pinned in ("claude-code", "claude"):
            raise ClaudeOnlyBackendError(
                f"❌ {label} exists only in Claude Code (`backend: claude-code`), but "
                f"{settings['claude_backend_source']} sends anthropic/* to OpenCode. Use the cast row's "
                "fallback or an -or twin, or clear the switch.", EXIT_ERROR)
        key = (label, settings["claude_backend_source"])
        if announce and key not in _announced:
            _announced.add(key)
            print(f"⚠️  CLAUDE BACKEND SWITCH: {settings['claude_backend_source']}=opencode sends {label} to OPENCODE "
                  "(Anthropic API billing), not to Claude Code on Max", file=stream or sys.stderr, flush=True)
        return "opencode"
    return "claude"


# @beacon[
#   id=oc-backend@claude_launch_choice,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Model and effort for a Claude launch from --model, --variant and agent_catalog routing fields with unchanged precedence and conflicts; validate efforts and native Max model ids dynamically through model_catalog without consulting display pricing.,
# ]
def claude_launch_choice(agent: str | None = None, model: str | None = None, variant: str | None = None) -> dict:
    """{"model": host model name, "effort": level, "model_ref": "anthropic/…#level"} for a Claude launch.
    Precedence as in oc_seat: --model beats the catalog model; --variant beats the model's #variant, which beats
    the agent effort. An explicit --variant that differs from an explicit --model#variant is a conflict."""
    from claude_headless.launch import _validated_model
    efforts = model_catalog.canonical_efforts()
    fields = agent_front_matter(agent) if agent else {"model": None, "backend": None}
    spec = model or fields["model"]
    if not spec:
        raise SeatError("❌ no model: give --model anthropic/… or an agent whose file has a `model:` line")
    parts = model_parts(spec)
    if parts["provider"] != "anthropic":
        raise SeatError(f"❌ {spec} is not an anthropic/* model: it runs on OpenCode, not Claude Code")
    if variant and model and parts["variant"] and parts["variant"] != variant:
        raise SeatError("❌ --model #thinking conflicts with --variant; choose one thinking level")
    file_variant = model_parts(fields["model"])["variant"] if fields["model"] else None
    effort = variant or parts["variant"] or file_variant
    if not effort:
        raise SeatError(f"❌ no thinking level for {spec}: give --variant ({'|'.join(efforts)})")
    if effort not in efforts:
        raise SeatError(f"❌ thinking level {effort!r} is not a Claude Code effort ({'|'.join(efforts)})")
    try:
        _validated_model(parts["model"])
    except model_catalog.InvalidModelsConfig:
        raise
    except ValueError:
        raise SeatError(f"❌ {parts['model']}: the Claude host admits haiku/sonnet/opus/fable or "
                        "claude-(haiku|sonnet|opus|fable)-N names only") from None
    return {"model": parts["model"], "effort": effort, "model_ref": f"anthropic/{parts['model']}#{effort}"}


# @beacon[
#   id=oc-backend@agy_launch_choice,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Resolve Antigravity model and thinking level against agent_catalog's native projection with bare model ids and model_catalog's launch default first, independent of TOML ordering. Explicit unsupported levels refuse; an unsupported inherited level uses the registered default with one explanation line. Return the same normalized launch choice for fresh, fork and resume callers.,
# ]
def agy_launch_choice(model: str, variant: str | None = None, *, inherited_variant: str | None = None) -> dict:
    """Resolve explicit model/variant first, then a supported inherited level, then the registered default.

    Unsupported explicit levels refuse. Unsupported inheritance is not a request: explain its replacement once.
    """
    entries = _antigravity_entries()
    supported = ", ".join(f"antigravity/{e['model']} with variant {e.get('effort')}" for _, e in entries) or "none"
    if not model or (isinstance(model, str) and not model.strip()):
        raise SeatError(f"❌ no Antigravity model: supported pair is {supported}")
    if isinstance(model, dict) or "/" in str(model):
        parts = model_parts(model)
        if parts["provider"] != "antigravity":
            raise SeatError(f"❌ {model} is not an antigravity/* model: supported pair is {supported}")
        model_id, spec_variant = parts["model"], parts["variant"]
    else:
        model_id, _, raw_variant = str(model).strip().partition("#")
        spec_variant = raw_variant or None
    if variant is not None and not str(variant).strip():
        raise SeatError(f"❌ empty thinking level for antigravity/{model_id}: supported pair is {supported}")
    if variant and spec_variant and spec_variant != variant:
        raise SeatError("❌ --model #thinking conflicts with --variant; choose one thinking level")
    matched = [(alias, entry) for alias, entry in entries if entry["model"] == model_id]
    if not matched:
        raise SeatError(f"❌ {model_id!r} is not a supported Antigravity model: supported pair is {supported}")
    effort = variant or spec_variant or inherited_variant or matched[0][1].get("effort")
    chosen = next(((alias, entry) for alias, entry in matched if entry.get("effort") == effort), None)
    if chosen is None and variant is None and spec_variant is None and inherited_variant is not None:
        chosen = matched[0]
        effort = chosen[1]["effort"]
        print(f"ℹ️ inherited thinking level {inherited_variant!r} is unsupported for antigravity/{model_id}; "
              f"using its supported level {effort!r}.", flush=True)
    if chosen is None:
        raise SeatError(f"❌ thinking level {effort!r} is not supported for antigravity/{model_id}: "
                        f"supported pair is {supported}")
    alias, entry = chosen
    return {"model": entry["model"], "effort": effort, "variant": effort, "agent": alias,
            "model_ref": f"antigravity/{entry['model']}#{effort}"}


# ------------------------------------------------------------------------------------ the host

def host_socket(environ: dict | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env[SOCKET_ENV]) if env.get(SOCKET_ENV) else DEFAULT_SOCKET


# @beacon[
#   id=oc-backend@HostConnection,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Required versus observer host IPC policy with post-gap capability refresh and explicit not-sent/possible-write outcomes; a ReaderUnavailable answer (a read never run) is waited out by a required call and is UNKNOWN (never no host, never lost) to an observer; transport flags never enter host params and no possibly written request is retried. Inside a keeper pass every call, its connect wait, Reader retries and health refresh included, ends by the pass's Claude host bound (PassDeadline host leg, the client's own deadline): a miss keeps its not-sent or possible-write class and trips the leg, and every later call of the pass is refused at once (EXIT_ERROR, nothing written, never a host gap).,
# ]
class HostConnection:
    """One endpoint with an explicit required/observer policy, never a post-write retry.

    Raw connections default to fast observation. ``connect`` opts required commands into
    indefinite connect-only waits; an observer lap passes ``wait=False``. Health is
    refreshed after a gap, not before each healthy call.

    Inside a keeper pass (``workflowy_invocation.pass_deadline``) each call has an end: the pass's Claude host leg
    (``PassDeadline.host_begin``), handed to the client as its deadline, so a stalled host answers "unknown, the next
    pass asks again", never a frozen keeper. Outside a pass nothing changes. An injected call adapter (a test double)
    is called as it is: only the socket client takes the deadline.
    """

    def __init__(self, socket_path: Path, client: Any = None, *, wait: bool = False):
        self.socket_path = Path(socket_path)
        if client is None:
            from claude_headless.client import Client
            client = Client(self.socket_path)
        self.client = client
        self.health: dict = {}
        self.health_at = 0.0
        self.wait = wait
        self.require_seats = False
        self._health_stale = False

    def _request(self, method, *, wait, on_reconnect=None, until=None, **params):
        from claude_headless.client import Client, ReaderUnavailable
        from claude_headless.errors import READER_UNAVAILABLE, error_code
        try:
            if isinstance(self.client, Client):   # ``until``: a keeper pass's bound, the client's own deadline
                return self.client.request(method, connect_wait=wait, on_reconnect=on_reconnect,
                                           **({} if until is None else {"deadline": until}), **params)
            # Existing injected clients are exact call adapters, not socket implementations.
            return self.client.call(method, **params)
        except Exception as error:   # noqa: BLE001 - only the Reader's refusal is recognized here; all else unchanged
            if isinstance(error, ReaderUnavailable) or error_code(error) == READER_UNAVAILABLE:
                raise _ReaderGap(str(error) or "ReaderUnavailable") from None
            raise

    def _accept_health(self, health):
        if not isinstance(health, dict) or health.get('protocol_version') != 1:
            raise SeatError(f"❌ {self.socket_path} answered health with an unknown protocol; nothing done")
        self.health = health
        self.health_at = time.monotonic()
        self._health_stale = False
        if self.require_seats and (health.get('seat_interface') or 0) < SEAT_INTERFACE:
            raise SeatError("❌ the running Claude host predates the seat interface (launch labels, last input): Claude "
                            "seats need Dan's guarded host restart at a settled moment "
                            "(scripts/claude_restart.sh). Use the cast row's fallback until then.", EXIT_NO_HOST)

    def _refresh_health(self, wait, until=None):
        from claude_headless.client import HostNotSent, HostReplyLost
        try:
            self._accept_health(self._request('health', wait=wait, until=until))
        except HostReplyLost as error:
            # Only the capability read was attempted; the caller's packet is still local.
            raise HostNotSent(error) from error

    def call(self, method: str, *, wait: bool | None = None, **params):
        """One host call under the caller's policy. A ``ReaderUnavailable`` answer ([ap:BQKQDF] item 22; contract §6)
        is a read the core never ran: a required call waits it out and asks again, like a host gap (no elapsed
        cutoff, the same notices); an observer reports the host unavailable (UNKNOWN), as for a gap. Nothing else is
        ever retried, and a call that may have written never is. Inside a keeper pass the call, all of it, ends by
        the pass's Claude host bound (``_pass_window``)."""
        from claude_headless.client import host_wait_notice
        policy = self.wait if wait is None else wait
        window = _pass_window(method)
        started, notice = time.monotonic(), 5.0
        with window[0].host_timed() if window else _unbounded():
            while True:
                try:
                    return self._call_once(method, policy, params, window)
                except _ReaderGap as gap:
                    if not policy:
                        raise SeatError(f"❌ Claude host {method}: its Reader is unavailable ({gap}); nothing was read",
                                        EXIT_UNKNOWN, lost=False) from None   # item 92: unknown, never no host
                    if window is not None:   # the client waited the Reader out to this call's bound: nothing was read
                        missed = window[0].host_expire(_host_what(method), total=window[2])
                        raise SeatError(f"❌ Claude host {method}: its Reader is unavailable ({gap}); {missed} (the "
                                        "keeper pass's bound); nothing was read", EXIT_UNKNOWN, lost=False) from None
                    waited = time.monotonic() - started
                    if waited >= notice:
                        host_wait_notice(self.socket_path, waited)
                        notice += 30
                    time.sleep(0.25)

    def _call_once(self, method: str, policy: bool, params: dict, window=None):
        from claude_headless.client import HostError, HostNotSent, HostReplyLost
        until = None if window is None else window[1]
        try:
            if method != 'health' and self._health_stale:
                self._refresh_health(policy, until)
            value = self._request(method, wait=policy, until=until,
                                  on_reconnect=((lambda: self._refresh_health(policy, until)) if method != 'health'
                                                else None),
                                  **params)
            if method == 'health':
                self._accept_health(value)
            return value
        except (HostNotSent, FileNotFoundError, ConnectionRefusedError) as e:
            self._health_stale = True
            cause = e.cause if isinstance(e, HostNotSent) else e
            missed = _bound_missed(window, method, e)
            if missed:
                raise SeatError(f"❌ Claude host {method}: not sent: {missed} (the keeper pass's bound); nothing was "
                                "written", EXIT_NO_HOST) from None
            raise SeatError(f"❌ no Claude host at {self.socket_path} ({type(cause).__name__}). Start it with `{HOST_START}`, "
                             "or use the cast row's fallback.", EXIT_NO_HOST) from None
        except HostReplyLost as e:
            self._health_stale = True
            missed = _bound_missed(window, method, e)
            if missed:
                raise SeatError(f"❌ Claude host {method}: {missed} (the keeper pass's bound), after a possible write: "
                                "query the exact receipt; NEVER repeat an uncertain Send", EXIT_UNKNOWN,
                                lost=True) from None
            raise SeatError(f"❌ Claude host {method}: {e}", EXIT_UNKNOWN, lost=True) from None
        except HostError as e:
            from claude_headless.errors import SEND_BUSY, error_code, error_dict, error_extra
            text = str(e)
            if error_code(e) == SEND_BUSY:   # an only-if-idle Send refused before any write
                reason = str(error_extra(e).get("reason") or "")
                raise SeatBusy(f"❌ Claude host {method}: {text}", reason, error=error_dict(e)) from None
            raise SeatError(f"❌ Claude host {method}: {text}", EXIT_ERROR, lost=False, error=error_dict(e)) from None
        except OSError as e:
            missed = _bound_missed(window, method, e)
            raise SeatError(f"❌ Claude host {method}: " + (f"{missed} (the keeper pass's bound), mid-call" if missed
                            else f"connection failed mid-call ({type(e).__name__})") + "; the outcome is unknown — "
                            "inspect, never repeat blindly", EXIT_UNKNOWN, lost=True) from None


@contextmanager
def _unbounded():
    yield


def _host_what(method: str) -> str:
    return f"the Claude host's {method}"


# @beacon[
#   id=oc-backend@_pass_window,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=The keeper pass's bound on one Claude host call (PassDeadline's host leg: its own per-call figure host_seconds, 10 s, and the pass's total, on its own trip), or None outside a pass (unbounded, as before). A tripped or spent leg refuses the call here, before any socket: SeatError EXIT_ERROR, nothing written, never a host gap, so a watch that waits gaps out (wait_ready, a receipt loop) stops instead of spinning to its own budget.,
# ]
def _pass_window(method: str):
    """→ (the open pass's PassDeadline, this call's end on time.monotonic(), whether that end is the leg's total left
    rather than its per-call figure), or None outside a keeper pass."""
    from workflowy_invocation import ClaudeHostUnreachable, current_pass_deadline
    deadline = current_pass_deadline()
    if deadline is None:
        return None
    left = deadline.host_remaining()
    try:
        until = deadline.host_begin(_host_what(method))
    except ClaudeHostUnreachable as refused:
        raise SeatError(f"❌ Claude host {method} not made: {refused}; the keeper's next pass asks again",
                        EXIT_ERROR, lost=False) from None
    return deadline, until, left < deadline.host_seconds   # the third: its window is the leg's total left


def _bound_missed(window, method: str, error: BaseException) -> str | None:
    """This call's failure was its window closing (the client's deadline: a timeout, or a connect wait that reached
    it) → the leg's words, now tripped; None for any other failure, which keeps its own words and class."""
    if window is None:
        return None
    deadline, until, by_total = window
    seen, chain = set(), [error]
    while chain:
        link = chain.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        if isinstance(link, TimeoutError):
            break
        chain += [getattr(link, "cause", None), link.__cause__, link.__context__]
    else:
        if time.monotonic() < until:
            return None
    return str(deadline.host_expire(_host_what(method), total=by_total))


# @beacon[
#   id=oc-backend@connect,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Checks Claude host health/seat capability on the selected socket; required callers wait through ENOENT/ECONNREFUSED without an elapsed cutoff, observers opt out with wait=False. Never auto-starts; refreshes capabilities after a gap, never retries a possible write.,
# ]
def connect(socket_path: Path | str | None = None, *, client: Any = None, require_seats: bool = True,
            environ: dict | None = None, wait: bool = True) -> HostConnection:
    """Checked required connection; ``wait=False`` keeps an observer's own lap/budget."""
    host = HostConnection(Path(socket_path) if socket_path else host_socket(environ), client, wait=wait)
    host.require_seats = require_seats
    host.call("health")
    return host


# ------------------------------------------------------------------------------------ ids

def is_claude_handle(handle: str | None) -> bool:
    """True for `cc-…` and for a bare canonical UUID (never an OpenCode id); bare hex stays OpenCode's."""
    h = (handle or "").strip().strip("`'\"")
    return h.startswith("cc-") or bool(_CANONICAL.fullmatch(h.lower()))


# @beacon[
#   id=oc-backend@resolve_claude_id,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The cc- router: exact UUID checked on the host or a unique ≥8-hex prefix, asked as inventory by prefix on a host that answers the questions (else today's paged summaries with old-host fallback); carries the caller's required/fast observation policy, never fuzzy or OpenCode's resolve_sid.,
# ]
def resolve_claude_id(handle: str, host: HostConnection, records: list[dict] | None = None,
                      *, wait: bool | None = None) -> str:
    """The exact `cc-<uuid>` a handle names, or a loud SeatError (no correction, no guess)."""
    h = (handle or "").strip().strip("`'\"")
    call = (lambda method, **params: host.call(method, wait=wait, **params)) if isinstance(host, HostConnection) else host.call
    body = (h[3:] if h.startswith("cc-") else h).lower()
    if _CANONICAL.fullmatch(body):
        from claude_headless.errors import EXECUTION_NOT_FOUND
        try:
            call("state", execution_id="cc-" + body)
        except SeatError as e:
            if e.code == EXECUTION_NOT_FOUND and not e.lost:
                raise SeatError(f"❌ no Claude session cc-{body} on the host at {host.socket_path}. Copy the id from the "
                                "tool output rather than retyping it.", code=EXECUTION_NOT_FOUND) from None
            raise
        return "cc-" + body
    if not h.startswith("cc-"):
        raise SeatError(f"❌ {handle!r} is not a Claude id (cc-…)", code="invalid_handle")
    flat = body.replace("-", "")
    if not re.fullmatch(r"[0-9a-f]+", flat) or len(flat) < 8:
        raise SeatError(f"❌ {handle!r}: give the exact cc-… id, or cc- plus at least 8 hex characters of it",
                        code="invalid_handle")
    # A prefix names one session among ALL of them: asked by its first 8 hex (no dash yet in a canonical UUID), then
    # judged by the whole prefix below, so a longer or dashed prefix keeps today's meaning exactly.
    from claude_headless.client import ask_inventory, list_all
    if records is not None:
        rows = records
    elif asks_questions(host):
        rows = question_pages(ask_inventory, call, "prefix", flat[:8], fields="summary")
    else:
        rows = list_all(call, all=True, summary=True)
    hits = sorted({r["native_uuid"] for r in rows if str(r.get("native_uuid", "")).replace("-", "").startswith(flat)})
    if len(hits) == 1:
        return "cc-" + hits[0]
    if not hits:
        from claude_headless.errors import EXECUTION_NOT_FOUND
        raise SeatError(f"❌ no Claude session on the host matches {handle!r}. Copy the id from the tool output.",
                        code=EXECUTION_NOT_FOUND)
    raise SeatError(f"❌ {handle!r} is ambiguous ({len(hits)} Claude sessions start with it); give more characters:\n"
                    + "\n".join(f"   cc-{sid}" for sid in hits[:8]), code="ambiguous_handle")


# ------------------------------------------------------------------------------------ busy and quota (D5)

# The busy rule lives in claude_headless/catalog/rules.py (contract rev 1 §3: one copy); the name stays here.
from claude_headless.catalog.rules import is_busy as seat_busy  # noqa: E402,F401


QUOTA_ALLOWED_STATUSES = ("allowed", "allowed_warning")
QUOTA_EXHAUSTED_STATUSES = ("rejected", "limited", "rate_limited", "blocked")   # = supervision's rejected statuses


def cursor_seq(cursor: Any) -> int:
    try:
        return int(str(cursor).rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return -1


def _accounts_module() -> Any:
    """The account selector module (claude_headless.accounts), or None before it exists (the default login only)."""
    try:
        from claude_headless import accounts
    except ImportError:
        return None
    return accounts


# @beacon[
#   id=oc-backend@selected_account,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The Claude login every launch, quota reading and frame filter uses: the selector's {label, config_dir (None for the unset default ~/.claude), epoch, identity}; a selector failure is a loud SeatError, never a silent fall back to another account.,
# ]
def selected_account() -> dict:
    """The selected Claude account. Before the account selector exists the one default login is the only account."""
    module = _accounts_module()
    if module is None:
        return dict(DEFAULT_ACCOUNT)
    try:
        selected = module.selected_account()
    except Exception as e:  # noqa: BLE001 - the selector owns this failure; never guess an account
        raise SeatError(f"❌ cannot read the selected Claude account ({type(e).__name__}: {e}); "
                        "fix the account registry before launching, or use the cast row's fallback") from None
    if not isinstance(selected, dict):
        raise SeatError("❌ the Claude account selector returned no account; fix the account registry")
    return {**DEFAULT_ACCOUNT, **selected}


# @beacon[
#   id=oc-backend@account_for_label,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Resolve any enrolled label through the live native logins (claude_headless.accounts.resolve_account) for an explicit read of that account's quota; the selection is neither consulted nor changed, and a label no enrolled Max login currently holds is a loud SeatError.,
# ]
def account_for_label(label: str) -> dict:
    """The Claude account an enrolled label names right now, with its real native identity.

    Used by `oc.sh usage --account ‹label›` so the Manager can inspect any account without selecting it.
    `resolve_account` asks each enrolled folder's own `claude auth status`, so a manual login change is never
    mistaken for the old label. Read-only: nothing about the registry or the selector is written.
    """
    module = _accounts_module()
    resolver = getattr(module, "resolve_account", None) if module is not None else None
    if resolver is None:
        raise SeatError("❌ cannot read a named Claude account: the Claude account selector is not installed "
                        "(oc.sh claude_accounts status)")
    try:
        account = resolver(label)
    except Exception as e:  # noqa: BLE001 - the selector's own message is the useful one, and it never carries a secret
        from claude_headless.errors import error_code, error_dict
        detail = str(e) or type(e).__name__
        raise SeatError(f"❌ cannot read the {label} Claude account: {detail}",
                        code=error_code(e), error=error_dict(e)) from None
    if not isinstance(account, dict):
        raise SeatError(f"❌ the Claude account selector returned no account for {label}")
    return {**DEFAULT_ACCOUNT, **account}


def credentials_path(account: dict | None = None) -> Path:
    """The selected account's native credential file (never opened here): the selector's path, else its config
    directory's `.credentials.json`; the default account is `~/.claude`, honouring an inherited CLAUDE_CONFIG_DIR
    only until the selector exists. `account` names an explicit read without selecting it."""
    module = _accounts_module()
    resolver = getattr(module, "credentials_path", None) if module is not None else None
    if resolver is not None:
        try:
            return Path(resolver(account))
        except Exception as e:  # noqa: BLE001 - never fall back to a different login on a selector error
            raise SeatError(f"❌ cannot locate the selected Claude login ({type(e).__name__}: {e})") from None
    selected = selected_account() if account is None else account
    base = selected.get("config_dir") or os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    return Path(base) / ".credentials.json"


def account_summary(account: dict | None = None) -> dict:
    """The account a published reading belongs to: label, epoch and identity only (no path, no secret, no token)."""
    selected = selected_account() if account is None else account
    return {key: selected.get(key) for key in ACCOUNT_KEYS}


def account_text(account: dict | None) -> str:
    """'work (login 1a2b3c4d, epoch 2)' — one printed reading's account label, identity fragment and epoch."""
    if not isinstance(account, dict) or not (account.get("label") or account.get("identity")):
        return "unknown"
    text = str(account.get("label") or "unknown")
    details = []
    if account.get("identity"):
        details.append(f"login {str(account['identity'])[:8]}")
    if account.get("epoch") is not None:
        details.append(f"epoch {account['epoch']}")
    return text + (f" ({', '.join(details)})" if details else "")


def claude_login_time(account: dict | None = None) -> float | None:
    """When the selected account's Claude login was written (its credential file's mtime), or None if unknown."""
    try:
        return credentials_path(account).stat().st_mtime
    except (OSError, SeatError):
        return None


def _is_unset_default(account: dict) -> bool:
    """True for the original login: the default folder (CLAUDE_CONFIG_DIR unset; an explicit ~/.claude counts) and a
    selector that has never moved (epoch 0). Only such a selector may claim a legacy frame with no account."""
    if account.get("epoch") not in (None, 0):
        return False
    config_dir = account.get("config_dir")
    if not config_dir:
        return True
    try:
        return Path(config_dir).expanduser().resolve() == (Path.home() / ".claude").resolve()
    except OSError:
        return False


def _frame_account(record: dict) -> dict | None:
    """The account a host record's rate-limit frame belongs to: a per-frame marker first, then its generation's."""
    for key in FRAME_ACCOUNT_KEYS:
        value = record.get(key)
        if isinstance(value, dict) and value:
            return value
    return None


def _frame_belongs_to(frame: dict, selected: dict) -> bool:
    """Whether a frame's account is the selected one. Identity (a hash of the login's account, not its token) decides
    when both sides carry it — Dan may relabel a folder, but the login behind it is what owns the quota. Without
    identities, a frame counts only when its epoch and label name the same selection. A frame that cannot be
    attributed to the selected account never counts (a wrong exhausted frame would block the new account)."""
    frame_identity, selected_identity = frame.get("identity"), selected.get("identity")
    if frame_identity and selected_identity:
        return frame_identity == selected_identity
    if frame_identity or selected_identity:
        return False
    frame_epoch, selected_epoch = frame.get("epoch"), selected.get("epoch")
    if frame_epoch is not None or selected_epoch is not None:
        if frame_epoch != selected_epoch:
            return False
    frame_label, selected_label = frame.get("label"), selected.get("label")
    return not (frame_label and selected_label) or frame_label == selected_label


def _is_annual(binding) -> bool:
    from claude_headless.accounts import ANNUAL_OAUTH

    return isinstance(binding, dict) and binding.get("mode") == ANNUAL_OAUTH


def _annual_binding(label, binding) -> dict | None:
    """The public stamp only. Never equate native identity with the routing stamp."""
    from claude_headless.accounts import valid_label
    from claude_headless.annual_enrollment import _REVISION

    if (not valid_label(label) or not _is_annual(binding) or binding.get("label") != label
            or not isinstance(binding.get("revision"), str) or not _REVISION.fullmatch(binding["revision"])):
        return None
    return {key: binding[key] for key in ("mode", "label", "revision")}


def _generation_binding(row: dict, label) -> dict | None:
    account = row.get("account")
    generation = row.get("generation")
    if (not isinstance(account, dict) or account.get("label") != label or type(generation) is not int
            or generation < 1 or not isinstance(row.get("execution_id"), str) or row.get("archived")):
        return None
    return _annual_binding(label, row.get("credential_binding"))


def _matches_annual_frame(row: dict, binding: dict) -> bool:
    return (_generation_binding(row, binding["label"]) == binding
            and row.get("last_rate_limit_account") == row["account"]
            and type(row.get("last_rate_limit_generation")) is int
            and row["last_rate_limit_generation"] == row["generation"])


def _annual_failure(candidates) -> bool:
    from claude_headless.accounts import known_login_expiry

    # Many generations share this revision. Ask the existing failure owner once per
    # distinct actual binding (the optional native identity may differ or be absent).
    witnesses = {json.dumps(row["credential_binding"], sort_keys=True) for row in candidates}
    return any(known_login_expiry(json.loads(witness)) for witness in witnesses)


# @beacon[
#   id=oc-backend@annual_meter_binding,
#   slice_labels=opc-claude-seats,opc-allocator,
#   kind=ast,
#   comment=Read the named annual enrollment metadata and require actual generation evidence for that exact revision. A replaced or positively failed revision cannot supply an observer meter; a mint or estimate alone is not route evidence.,
# ]
def annual_meter_binding(label: str, records: Callable[[], list[dict]]) -> dict | None:
    """Observer binding, not admission; no native process, probe, or direct credential access."""
    from claude_headless.accounts import ANNUAL_OAUTH, valid_label
    from claude_headless.annual_enrollment import status

    if not valid_label(label):
        return None
    meta = status(label)
    if meta.get("label") != label or meta.get("phase") not in ("stored", "expired"):
        return None  # The estimated deadline alone proves neither readiness nor native auth failure.
    binding = _annual_binding(label, {**meta, "mode": ANNUAL_OAUTH})
    if binding is None:
        return None
    candidates = [row for row in records() if _generation_binding(row, label) == binding]
    if _annual_failure(candidates):
        return None
    if any(row.get("state") == "ready" or _matches_annual_frame(row, binding) for row in candidates):
        return binding
    return None


def _native_reset(value):
    """Native numeric epoch seconds or milliseconds, as in the qualification reader."""
    if type(value) not in (int, float) or value <= 0 or not math.isfinite(value):
        return None
    return value / 1000 if value >= 100_000_000_000 else value


def _annual_rate_windows(info: dict, now: float, current: bool) -> dict:
    """Account wide windows from one frame, never Fable, child, or paid allowance."""
    windows = {}
    unified = info.get("unifiedWindows")
    unified = unified if isinstance(unified, dict) else {}
    for kind in ("seven_day", "five_hour"):
        flat = info if (info.get("rateLimitType") == kind and info.get("isUsingOverage") is not True
                        and info.get("scope") in (None, "account") and info.get("model") is None) else None
        window = unified.get(kind, flat)
        if not isinstance(window, dict) or window.get("scope") not in (None, "account") or window.get("model") is not None:
            continue
        used, reset = window.get("utilization"), _native_reset(window.get("resetsAt"))
        if flat is not None and window is not flat and (
            (flat.get("utilization") is not None and flat["utilization"] != used)
            or (flat.get("resetsAt") is not None and _native_reset(flat["resetsAt"]) != reset)
        ):
            continue
        used = used if type(used) in (int, float) and 0 <= used <= 1 else None
        passed = reset is not None and reset <= now
        if used is not None or reset is not None:
            windows[kind] = {"utilization": used if current and reset is not None and not passed else None,
                             "resets_at": reset, "reset_passed": passed}
    return windows


def _annual_quota_snapshot(records: list[dict], now: float, account: dict, credential_binding: dict) -> dict:
    from oc_usage import claude_observation_current

    binding = _annual_binding(account.get("label"), credential_binding)
    best, best_key = None, None
    candidates = [row for row in records if _generation_binding(row, binding["label"]) == binding] if binding else []
    if not _annual_failure(candidates):
        for row in candidates:
            if not _matches_annual_frame(row, binding):
                continue
            info, at = row.get("last_rate_limit_info"), row.get("last_rate_limit_at")
            seq = cursor_seq(row.get("last_rate_limit_cursor"))
            if (not isinstance(info, dict) or not info or type(at) not in (int, float) or not 0 < at <= now
                    or seq < 0):
                continue
            if best is None or (at, seq) > best_key:
                best, best_key = row, (at, seq)
    info = best["last_rate_limit_info"] if best is not None else {}
    as_of = best_key[0] if best is not None else None
    age = now - as_of if as_of is not None else None
    stale = as_of is not None and not claude_observation_current(as_of, now)
    windows = _annual_rate_windows(info, now, not stale)
    reset = _native_reset(info.get("resetsAt"))
    kind = info.get("rateLimitType")
    if not isinstance(kind, str) or not re.fullmatch(r"(?:seven_day(?:_[a-z0-9_]+)?|five_hour|weekly_all|weekly_scoped|overage)", kind):
        kind = None
    if reset is None and kind in windows:
        reset = windows[kind]["resets_at"]
    status = info.get("status")
    status = status if status in QUOTA_ALLOWED_STATUSES + QUOTA_EXHAUSTED_STATUSES else None
    overage_status = info.get("overageStatus")
    overage_status = overage_status if overage_status in QUOTA_ALLOWED_STATUSES + QUOTA_EXHAUSTED_STATUSES else None
    overage_reset = _native_reset(info.get("overageResetsAt"))
    overage_passed = overage_reset is not None and overage_reset <= now
    overage_state = ("allowed" if overage_status in QUOTA_ALLOWED_STATUSES else
                     "rejected" if overage_status in QUOTA_EXHAUSTED_STATUSES else "unknown")
    if stale or overage_passed:
        overage_state = "unknown"
    reason = info.get("overageDisabledReason")
    if reason not in ("out_of_credits", "spend_limit_reached", "monthly_limit_reached",
                      "org_level_disabled", "user_disabled"):
        reason = None  # Do not copy unbounded native diagnostics into a public reading.
    using = info.get("isUsingOverage")
    overage = {"state": overage_state, "overageStatus": overage_status, "overageDisabledReason": reason,
               "isUsingOverage": using if type(using) is bool else None, "overageResetsAt": overage_reset,
               "observed_at": as_of, "age_seconds": age, "stale": stale, "reset_passed": overage_passed}
    account_status = (kind in ("seven_day", "weekly_all", "five_hour", "overage")
                      and info.get("scope") in (None, "account") and info.get("model") is None)
    exhausted = (not stale and account_status and status in QUOTA_EXHAUSTED_STATUSES
                 and not (reset is not None and reset <= now)
                 and not (kind == "overage" and overage_passed))
    return {"known": best is not None, "account": account_summary(account), "credential_binding": binding,
            "status": status, "type": kind, "resets_at": reset, "exhausted": exhausted,
            "using_overage": overage["isUsingOverage"] is True and not stale and not overage_passed,
            "windows": windows, "native_overage": overage, "as_of": as_of, "age_seconds": age, "stale": stale,
            "source": best["execution_id"] if best else None, "generation": best["generation"] if best else None,
            "cursor": best["last_rate_limit_cursor"] if best else None}


# @beacon[
#   id=oc-backend@quota_snapshot,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Select the newest matching quota frame by (last_rate_limit_at, cursor_seq). Stored OAuth matches _frame_account/_frame_belongs_to, counts unattributed legacy frames for unset default epoch 0 when last_rate_limit_at >= claude_login_time (.credentials.json mtime), rewrites reset-passed windows to 0.0, treats unknown status as not exhausted, and joins _quota_usage (shared 120 s cache, swallowing errors) via extra_usage_entitlement. Annual bindings delegate to _annual_quota_snapshot (exact generation/account witnesses, 120 s freshness, elapsed windows unknown).,
# ]
def quota_snapshot(records: list[dict], now: float | None = None, login_at: float | None = None,
                   account: dict | None = None, *, include_extra_usage: bool = False,
                   usage_reading: dict | None = None, credential_binding: dict | None = None) -> dict:
    """{"known": False, "account": …} when no record carries a rate-limit frame for the selected account, else the
    freshest one's windows and that account.

    Freshest by wall-clock time (`last_rate_limit_at`) first, the cursor sequence only as a tie-break: cursor
    sequences are per session, so after an account switch an old session's high sequence would otherwise keep a
    dead frame in charge. Frames of another account are ignored (the quota belongs to the login the next launch
    uses); a frame with no account at all counts only for the untouched default login and only when recorded after
    that login was written (`login_at`, default the selected credential file's time). With none left the quota is
    unknown, which warns and passes. Optional extra usage uses the same pinned account's shared
    OAuth reader (no renewal); usage_reading injects an offline reading for that join.
    An explicit annual binding projects only native evidence; the annual guard joins the shared meter separately."""
    now = time.time() if now is None else now
    if _is_annual(credential_binding):
        return _annual_quota_snapshot(records, now, account or {}, credential_binding)
    selected = selected_account() if account is None else account
    login_at = claude_login_time(selected) if login_at is None else login_at
    legacy_default = _is_unset_default(selected)
    best, best_key = None, None
    for r in records:
        if _is_annual(r.get("credential_binding")):
            continue  # An annual record's routing identity is not a stored OAuth grant.
        info = r.get("last_rate_limit_info")
        if not isinstance(info, dict) or not info:
            continue
        at = r.get("last_rate_limit_at")
        frame_account = _frame_account(r)
        if frame_account is not None:
            if not _frame_belongs_to(frame_account, selected):
                continue
        else:  # recorded before host records named their account
            if not legacy_default:
                continue
            if isinstance(login_at, (int, float)) and isinstance(at, (int, float)) and at < login_at:
                continue
        key = (at if isinstance(at, (int, float)) else float("-inf"), cursor_seq(r.get("last_rate_limit_cursor")))
        if best is None or key > best_key:
            best, best_key = r, key
    info = best["last_rate_limit_info"] if best is not None else {}
    windows = {}
    unified = info.get("unifiedWindows")
    # Absent, null or reshaped windows read as none: never a crash that would refuse every launch; the frame's status
    # and the windows that do parse still apply.
    for name, w in (unified.items() if isinstance(unified, dict) else ()):
        if not isinstance(w, dict):
            continue
        util = w.get("utilization")
        reset = w.get("resetsAt")
        passed = isinstance(reset, (int, float)) and reset <= now
        windows[name] = {"utilization": 0.0 if passed else util, "raw_utilization": util,
                         "resets_at": reset, "reset_passed": passed}
    resets = info.get("resetsAt")
    status = str(info.get("status") or "allowed")
    # Only a status known to mean "no more quota" counts as exhausted. A status this code has never seen warns and
    # passes (the utilization lines still apply): a renamed value from Claude Code must not refuse every start.
    exhausted = (status in QUOTA_EXHAUSTED_STATUSES
                 and not (isinstance(resets, (int, float)) and resets <= now))
    snap = {"known": best is not None, "status": info.get("status"), "type": info.get("rateLimitType"), "resets_at": resets,
            "exhausted": exhausted, "status_unknown": status not in QUOTA_ALLOWED_STATUSES + QUOTA_EXHAUSTED_STATUSES,
            "using_overage": bool(info.get("isUsingOverage")), "windows": windows,
            "overage_status": info.get("overageStatus"), "overage_disabled_reason": info.get("overageDisabledReason"),
            "overage_resets_at": info.get("overageResetsAt"),
            "source": (best or {}).get("execution_id"), "as_of": (best or {}).get("last_rate_limit_at"),
            "account": account_summary(selected)}
    if include_extra_usage or usage_reading is not None:
        reading = _quota_usage(selected, now) if usage_reading is None else usage_reading
        snap.update(extra_usage_entitlement(snap, reading, now))
    return snap


def _quota_usage(account: dict, now: float) -> dict:
    """The existing account-bound, coalesced OAuth reader; never renew or start Claude."""
    try:
        from oc_usage import claude_usage
        return claude_usage(account=account, now=now)
    except Exception:  # an unavailable reading is unknown, never a new admission failure
        return {"ok": False}


QUOTA_WITNESS = "quota-witness"
"""The execution id of a witness row: an annual-lane fact the quota question answers that is not a frame."""


QUESTIONS_RECHECK_S = 30.0
"""How long a connection's cached health may say "no questions" before it is read again ([ap:BQKQDF] item 55)."""


def asks_questions(host: Any) -> bool:
    """Whether this host answers the six questions (contract rev 1 §4: its health announces ``questions``). Every
    converted call site asks its question only then; an older host keeps today's one read (the helpers' fallback
    bodies would take several reads per fact there). A HostConnection whose health, read at least
    QUESTIONS_RECHECK_S ago, lacked ``questions`` reads health once more, so a long-lived caller follows a restart
    onto a host that answers them instead of staying on today's reads (item 55)."""
    health = getattr(host, "health", None) or {}
    if health.get("questions"):
        return True
    if isinstance(host, HostConnection) and health and time.monotonic() - host.health_at >= QUESTIONS_RECHECK_S:
        try:
            host.call("health")
        except SeatError:
            return False
        return bool((host.health or {}).get("questions"))
    return False


def _host_call(host: Any, wait: bool | None) -> Callable:
    """The caller's explicit wait policy on every call, as each reader passed it before (None: the host's own)."""
    if wait is None:
        return host.call
    return lambda method, **params: host.call(method, wait=wait, **params)


def question_pages(ask: Callable, *args, **kwargs) -> list[dict]:
    """Every page of one ``live`` or ``inventory`` answer (client.ask_live / ask_inventory), through its own cursor:
    the same selection continued, never a second one."""
    rows, cursor = [], None
    while True:
        page = ask(*args, **kwargs, **({"cursor": cursor} if cursor is not None else {}))
        rows += [row for row in page.get("rows") or [] if isinstance(row, dict)]
        if not page.get("has_more"):
            return rows
        if not isinstance(page.get("cursor"), str) or not page["cursor"] or page["cursor"] == cursor:
            raise SeatError("❌ Claude host question: its cursor made no progress; nothing decided")
        cursor = page["cursor"]


# @beacon[
#   id=oc-backend@busy_sessions,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Cap population reader: pages host v1 list(live=True, summary=True) including kept tombstones and filters by seat_busy (catalog.rules.is_busy). Used by quota_guard and oc_claude.launch_refusal.,
# ]
def busy_sessions(host: Any, *, wait: bool | None = None) -> list[dict]:
    """Every busy Claude session (seat_busy) as a summary row, from v1 ``list live=True``: the live set with its kept
    tombstones ([ap:BQKQDF] item 40: ``ask_live`` drops those), never the default window. Busy implies kept, so
    nothing busy is outside it."""
    from claude_headless.client import list_all
    return [row for row in list_all(_host_call(host, wait), live=True, summary=True) if seat_busy(row)]


# @beacon[
#   id=oc-backend@conductor_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Identify Conductor forks (fork_source naming a role in config/seat_roles.toml [fork_exclusions].excluded_from_cap_fork_sources) excluded from the TOML-derived SEAT_ROLES concurrency caps.,
# ]
def conductor_fork(labels) -> bool:
    """Whether a session's launch labels make it a Conductor fork (``fork_source`` names a role excluded by
    config/seat_roles.toml's [fork_exclusions].excluded_from_cap_fork_sources, today ``conductor``; oc_seat fork
    --self, contract [ap:CCKOJZ] §9.4): left out of the Claude seat cap, never counted toward it and never refused
    by it (§9.7, rulings R2 and R11). The host's check_launch makes the same test on its cards."""
    return isinstance(labels, dict) and labels.get("fork_source") in excluded_from_cap_fork_sources()


def counted_seat(row: dict) -> bool:
    """Whether a session counts toward the seat cap (Dan's ruling D5): role worker, helper or base, and not a
    Conductor fork (conductor_fork). Busy-ness is the caller's (seat_busy)."""
    return row.get("role") in SEAT_ROLES and not conductor_fork(row.get("labels"))


def seat_cap_refusal(busy: list[dict], cap: int, *, role: str | None, account: dict | None) -> SeatError:
    """The seat cap's one refusal (exit 7, Dan's ruling D5), journaled, listing up to eight busy seats."""
    listing = "\n".join(f"   {r.get('execution_id')} · {r.get('role')} · {r.get('socket') or '—'}" for r in busy[:8])
    journal_guard_refusal("seat_cap", f"Claude seat cap: {len(busy)} seat(s) already busy (cap {cap})",
                          role=role, account=account, busy_seats=len(busy))
    return SeatError(f"❌ Claude seat cap: {len(busy)} seat(s) already busy (cap {cap}); wait for one to finish, "
                     f"or use the cast row's fallback:\n{listing}", EXIT_CAP)


def _annual_terms(account: dict | None, credential_binding: dict | None) -> list[dict]:
    """The annual lanes quota_rows asks for, as the quota question's {label, revision}: the binding's own revision;
    else the account's current enrollment; with neither, every enrolled login's current enrollment (the revision
    annual_meter_binding and an admitted binding name). A registry that cannot be read is a loud SeatError."""
    from claude_headless import accounts
    from claude_headless.annual_enrollment import status

    if _is_annual(credential_binding):
        binding = _annual_binding(credential_binding.get("label"), credential_binding)
        return [{"label": binding["label"], "revision": binding["revision"]}] if binding else []
    if account is not None:
        labels = [account.get("label")]
    else:
        try:
            labels = accounts.account_labels()
        except Exception as e:  # noqa: BLE001 - the registry owns this failure; never a silently empty annual lane
            raise SeatError(f"❌ cannot list the enrolled Claude logins for the annual quota lane "
                            f"({type(e).__name__}: {e})") from None
    terms = []
    for label in dict.fromkeys(labels):
        if not accounts.valid_label(label):
            continue
        meta = status(label)
        binding = (_annual_binding(label, {**meta, "mode": accounts.ANNUAL_OAUTH})
                   if meta.get("label") == label and meta.get("phase") in ("stored", "expired") else None)
        if binding is not None:
            terms.append({"label": label, "revision": binding["revision"]})
    return terms


def _annual_witnesses(label: str, lane: dict) -> list[dict]:
    """The annual lane's two facts that are not frames, as rows its choosing rules read unchanged: one row per distinct
    credential binding of the label and revision (``_annual_failure`` asks the failure owner about each), the first
    marked ``ready`` when any of its generations is (``annual_meter_binding``). No rate-limit field: never a frame,
    never a source."""
    bindings = [binding for binding in lane.get("bindings") or [] if isinstance(binding, dict)]
    if lane.get("any_ready") and not bindings and isinstance(lane.get("frames"), list):
        bindings = [binding for row in lane["frames"][:1] if isinstance(binding := row.get("credential_binding"), dict)]
    return [{"execution_id": QUOTA_WITNESS, "quota_witness": True, "generation": 1, "archived": False,
             "account": {"label": label}, "credential_binding": binding,
             "state": "ready" if lane.get("any_ready") and index == 0 else None}
            for index, binding in enumerate(bindings)]


# @beacon[
#   id=oc-backend@quota_rows,
#   slice_labels=opc-claude-seats,opc-allocator,
#   kind=ast,
#   comment=The one quota row source: record-shaped rows on which quota_snapshot, _annual_guard_snapshot and annual_meter_binding answer exactly as on every record. A host that announces questions answers the quota question (each login's newest frames, and the annual lanes' frames, bindings and readiness as witness rows), sized by logins and epochs, never sessions; an older host keeps today's default-window read. An unreadable host is a SeatError.,
# ]
def quota_rows(host: Any, *, account: dict | None = None, credential_binding: dict | None = None,
               wait: bool | None = False) -> list[dict]:
    """The rows every quota reading chooses from, never a read of the whole inventory.

    On a host whose health announces ``questions``: the quota question's candidates (contract rev 1 §4): the four
    newest frame rows of each stored login group, and for each annual lane asked (``_annual_terms``) its four newest
    own-generation frames plus witness rows for its distinct bindings and readiness (``_annual_witnesses``). With no
    account it serves every enrolled login at once, stored and annual lanes (``oc_usage.ClaudeMeterRead`` hands one
    list to all of them). On an older host (or the client's fallback answer): today's default-window read. The choosing
    rules stay in ``quota_snapshot`` and its annual lane. ``wait`` is the caller's explicit policy (None: the host's
    own). An unreadable host raises SeatError, as every quota reader's read does today."""
    from claude_headless import client

    call = _host_call(host, wait)
    if not asks_questions(host):
        return client.list_all(call, summary=True)
    terms = _annual_terms(account, credential_binding)
    answer = client.ask_quota(call, **({"annual": terms[0]} if terms else {}))
    if answer.get("fallback"):
        return list(answer.get("stored") or [])
    rows = list(answer.get("stored") or [])
    for index, term in enumerate(terms):
        lane = (answer if index == 0 else client.ask_quota(call, annual=term)).get("annual") or {}
        rows += [row for row in lane.get("frames") or [] if isinstance(row, dict)]
        rows += _annual_witnesses(term["label"], lane)
    return rows


# @beacon[
#   id=oc-backend@extra_usage_entitlement,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Join fresh same-login OAuth monthly entitlement with the newest native overage evidence; a current out_of_credits stops paid work, newer allowed supersedes older rejection, and unknown ordering admits enabled not-exhausted entitlement. No prepaid balance inference or near-end reserve.,
# ]
def extra_usage_entitlement(snap: dict, reading: dict, now: float) -> dict:
    """Paid subscription admission, separate from the weekly allotment and the global seat cap.

    Native credit rejection is current for the OAuth reader's existing 120-second observation
    interval. Missing ordering never turns enabled entitlement into a new refusal. The provider
    still enforces the actual balance; neither cached money nor an old allowed frame guarantees it.
    """
    from oc_usage import CLAUDE_TTL
    valid = (reading.get("ok") is True and not reading.get("stale")
             and _frame_belongs_to(reading.get("account") or {}, snap.get("account") or {}))
    extra = reading.get("extra_usage") if valid else None
    extra = extra if isinstance(extra, dict) else {}
    observed = reading.get("observed_at") if valid else None
    at = snap.get("as_of")
    fresh_frame = type(at) in (int, float) and 0 <= now - at <= CLAUDE_TTL
    native_allowed = snap.get("overage_status") in QUOTA_ALLOWED_STATUSES or snap.get("using_overage")
    newer_allowed = (snap.get("overage_status") in QUOTA_ALLOWED_STATUSES
                     and type(at) in (int, float) and type(observed) in (int, float)
                     and at > observed and fresh_frame)
    reason = extra.get("disabled_reason")
    state = "unknown"
    cap, used = extra.get("monthly_limit"), extra.get("used_credits")
    reached = (extra.get("spend_limit_reached") is True or
               (type(cap) in (int, float) and math.isfinite(cap) and cap >= 0 and
                type(used) in (int, float) and math.isfinite(used) and used >= cap))
    if extra.get("is_enabled") is True and not reached and not reason and not extra.get("user_disabled"):
        state = "available"
    elif reached:
        state, reason = "exhausted", "monthly spend limit reached"
    elif extra.get("is_enabled") is False or extra.get("user_disabled") or reason:
        state, reason = "disabled", reason or "extra usage disabled"
    if (newer_allowed and not reached) or (state == "unknown" and native_allowed and fresh_frame):
        state, reason = "available", None
    native_reason = snap.get("overage_disabled_reason")
    if fresh_frame and snap.get("overage_status") == "rejected" and native_reason in (
            "out_of_credits", "spend_limit_reached", "monthly_limit_reached"):
        state, reason = "exhausted", native_reason
    elif (fresh_frame and snap.get("overage_status") == "rejected"
          and native_reason in ("org_level_disabled", "user_disabled")
          and (not valid or type(observed) in (int, float) and at >= observed)):
        state, reason = "disabled", native_reason
    kind = snap.get("type")
    subscription_window = (kind is None or kind in ("overage", "five_hour", "weekly_all", "weekly_scoped")
                           or isinstance(kind, str) and kind.startswith("seven_day"))
    return {"extra_usage": extra or None, "extra_usage_state": state,
            "extra_usage_available": state == "available", "extra_usage_reason": reason,
            "extra_usage_covers_limit": state == "available" and subscription_window,
            "extra_usage_observed_at": observed}


def extra_usage_line(extra: dict | None) -> str:
    """Display the monthly cap in its reported currency, never as a prepaid balance."""
    if not isinstance(extra, dict) or extra.get("is_enabled") is None:
        return "extra usage: unknown · prepaid balance unknown"
    enabled = extra.get("is_enabled") is True
    text = "extra usage: " + ("on" if enabled else "off")
    def money(value):
        return _extra_money({"amount_minor": value, "currency": extra.get("currency"),
                             "exponent": extra.get("decimal_places")})
    if enabled:
        text += (f" · monthly spend-cap headroom {money(extra.get('monthly_remaining'))}"
                 f" (used {money(extra.get('used_credits'))} of {money(extra.get('monthly_limit'))})")
    if extra.get("disabled_reason") or extra.get("spend_limit_reached"):
        text += " · " + str(extra.get("disabled_reason") or "monthly spend limit reached")
    balance = extra.get("prepaid_balance")
    if isinstance(balance, dict):
        text += " · prepaid balance " + _extra_money(balance)
    else:
        text += " · prepaid balance unknown"
    return text


def _extra_money(balance: dict) -> str:
    """A balance uses its own currency/exponent, not the spend-cap denomination."""
    amount, currency, places = balance.get("amount_minor"), balance.get("currency"), balance.get("exponent")
    if type(amount) in (int, float) and math.isfinite(amount) and currency and type(places) is int and 0 <= places <= 9:
        return f"{currency} {amount / 10 ** places:.{places}f}"
    return "unknown"


def hhmm(epoch: Any) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(float(epoch)))
    except (TypeError, ValueError, OverflowError):
        return "?"


def quota_line(snap: dict) -> str:
    """One human line: '🔋 Max quota: seven-day 3% (resets Mon 09:00) · account work (login 1a2b3c4d, epoch 2)'; an
    unknown quota says so, and a known one always names its account. Joined extra usage shows
    monthly cap headroom separately from prepaid balance and names any current refusal."""
    if "native_overage" in snap:
        overage = snap["native_overage"]
        source = snap.get("meter_source") or "annual native frame"
        week = snap["windows"].get("seven_day") or {}
        used = week.get("utilization")
        weekly = ("weekly unknown" if used is None else
                  f"weekly {used:.1%} (resets {hhmm(week.get('resets_at'))})")
        age = f" · as of {hhmm(snap['as_of'])}" if snap.get("as_of") is not None else ""
        native_age = (f" · native as of {hhmm(overage['observed_at'])}"
                      if overage.get("observed_at") is not None else "")
        rejected = " · provider rejected this window" if snap.get("exhausted") else ""
        return (f"🔋 Max quota: {weekly} · account {account_text(snap.get('account'))} · {source}{age}"
                f" · native overage {overage['state']}{native_age}{rejected}")
    if not snap.get("known"):
        account = snap.get("account") if isinstance(snap.get("account"), dict) else None
        return ("🔋 Max quota: unknown (no rate-limit frame for this account on the host yet)"
                + (f" · account {account_text(account)}" if account else "")
                + (" · " + extra_usage_line(snap.get("extra_usage")) if "extra_usage_state" in snap else ""))
    parts = []
    for name, label in (("seven_day", "seven-day"),):
        w = snap["windows"].get(name)
        if not w or not isinstance(w.get("utilization"), (int, float)):
            continue
        reset = (" (reset since)" if w["reset_passed"] else
                 f" (resets {time.strftime('%a %H:%M', time.localtime(w['resets_at']))})"
                 if isinstance(w.get("resets_at"), (int, float)) else "")
        parts.append(f"{label} {w['utilization']:.0%}{reset}")
    age = ""
    if isinstance(snap.get("as_of"), (int, float)):
        age = f" · as of {hhmm(snap['as_of'])}"
    line = "🔋 Max quota: " + (" · ".join(parts) or "no utilization windows in the frame") + age
    account = snap.get("account") if isinstance(snap.get("account"), dict) else None
    if account:
        line += f" · account {account_text(account)}"
    if "extra_usage_state" in snap:
        line += " · " + extra_usage_line(snap.get("extra_usage"))
        if snap.get("extra_usage_reason"):
            line += " · " + str(snap["extra_usage_reason"])
    if snap.get("exhausted"):
        line += f" · ⏸️ EXHAUSTED ({snap.get('type') or '?'}), resets {hhmm(snap.get('resets_at'))}"
        if snap.get("extra_usage_covers_limit"):
            line += " · extra usage available beyond this subscription window"
    elif snap.get("status_unknown"):
        line += f" · ⚠️ status {snap.get('status')!r} not recognised (not counted as exhausted)"
    return line


# @beacon[
#   id=oc-backend@start_lock,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Client-side flock on <host.socket_path.parent>/seat-start.lock (120 s budget) serializing self-fork precheck, quota_guard, and Claude launch/resume across processes beside Host.launch_lock.,
# ]
@contextmanager
def start_lock(host: HostConnection, budget: float = 120.0):
    """Serializes the cap check with the launch it admits, across processes (one lock file beside the host socket)."""
    import fcntl   # here, not at import: oc_seat imports this module and must still load where fcntl is absent
    path = host.socket_path.parent / "seat-start.lock"
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        raise SeatError(f"❌ cannot open the seat start lock {path}: {e}") from None
    try:
        t0 = time.monotonic()
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - t0 > budget:
                    raise SeatError(f"❌ another Claude seat start held {path} for {budget:.0f}s; nothing started") from None
                time.sleep(0.2)
        yield
    finally:
        os.close(fd)


# @beacon[
#   id=oc-backend@_annual_guard_snapshot,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Build annual-lane quota admission by calling oc_usage.account_usage (monthly-first, falling back to _annual_quota_snapshot within 120 s freshness) and joining extra_usage_entitlement; native overage rejection wins over monthly figures and an unmeasured enabled toggle becomes unknown.,
# ]
def _annual_guard_snapshot(rows, account, binding, now) -> dict:
    from oc_usage import account_usage, current_claude_week

    if _annual_binding(account.get("label"), binding) is None:
        return quota_snapshot([], now, account=account, credential_binding=binding)
    reading, _ = account_usage(account["label"], now=now, rows=rows, credential_binding=binding)
    native = reading["native_quota"]
    overage = reading["native_overage"]
    week = current_claude_week(reading)
    using = overage["isUsingOverage"] is True and not overage["stale"] and not overage["reset_passed"]
    # Native allowed is positive evidence, not spend. An exact refusal wins even over a
    # contradictory using flag or fresh monthly dollar figures.
    rejected = overage["state"] == "rejected" or (native["exhausted"] and native["type"] == "overage")
    monthly = reading if reading.get("monthly") is None else {}
    joined = extra_usage_entitlement({"account": reading["account"], "as_of": overage["observed_at"],
                                      "type": native["type"], "overage_status": "allowed"
                                      if overage["state"] == "allowed" else None},
                                     monthly, time.time() if now is None else now)
    state, reason = joined["extra_usage_state"], joined["extra_usage_reason"]
    if rejected:
        state, reason = "exhausted", overage["overageDisabledReason"] or "provider rejected overage"
    elif state == "available" and overage["state"] != "allowed":
        extra = reading.get("extra_usage") or {}
        cap, used = extra.get("monthly_limit"), extra.get("used_credits")
        if not (type(cap) in (int, float) and type(used) in (int, float) and 0 <= used < cap < math.inf):
            state = "unknown"  # An enabled billing toggle is not a measured paid allowance.
    return {**native, "known": week is not None or native["observed_at"] is not None,
            "account": account_summary(account), "credential_binding": reading["credential_binding"],
            "windows": {"seven_day": {"utilization": week["percent"] / 100, "resets_at": week["resets_at"]}}
            if week is not None else {},
            "native_overage": overage, "as_of": reading.get("observed_at"),
            "meter_source": reading.get("source"), "using_overage": using,
            "extra_usage_state": state, "extra_usage_reason": reason,
            "extra_usage_covers_limit": state == "available" and joined["extra_usage_covers_limit"]
            and not native["exhausted"]}


# @beacon[
#   id=oc-backend@quota_guard,
#   slice_labels=opc-basic,opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=D5 Claude start/follow-up admission against load_settings thresholds: reads quota_rows (or list_all on older hosts), branches stored vs annual snapshot, enforces subscription-only on labels.row=='RESEARCH.explain' (with upfront _quota_usage meter check), warns-through weekly high on non-support follow-ups unless extra usage is disabled/exhausted, appends refusals to seat-refusals.jsonl via journal_guard_refusal (swallowing errors), and enforces the global seat cap over busy_sessions/counted_seat excluding conductor_fork(labels).,
# ]
def quota_guard(host: HostConnection, *, role: str, settings: dict | None = None, records: list[dict] | None = None,
                exclude: str | None = None, now: float | None = None, out: Callable = print,
                follow_up: bool = False,
                account: dict | None = None, credential_binding: dict | None = None,
                labels: dict | None = None) -> dict:
    """Admit on weekly room OR usable subscription extra usage ([ap:6932VR]). Follow-up weekly
    quota only warns; known disabled/exhausted paid entitlement stops overage, never the mere use
    of overage. RESEARCH.explain workers are subscription-only, including new follow-up inputs; a Manager is not
    subject to that support rule. The unchanged global cap still applies. Callers without a launch ticket,
    such as quick preflight, observe a separate default admission and release it without starting work.
    ``records`` (a caller's own rows) answers both the quota and the cap with no host call. Otherwise a host that
    answers the questions gives the quota through quota_rows and the cap's population through busy_sessions; an
    older host keeps today's one default-window read for both. ``labels`` (the session's launch labels): a Conductor
    fork's (conductor_fork) is never refused by the cap, and busy Conductor forks are never counted toward it.
    """
    from claude_headless.client import list_all
    settings = load_settings() if settings is None else settings
    if account is None and (getattr(host, "health", {}) or {}).get("account_admission"):
        from oc_claude import account_admission, new_execution_id

        with account_admission(host, new_execution_id(), out=out) as admission:
            account = admission.get("account")
            credential_binding = admission.get("credential_binding")
    if records is None and not asks_questions(host):
        records = list_all(host.call)   # an older host: today's one read answers the quota and the cap
    rows = records if records is not None else quota_rows(
        host, account=selected_account() if account is None else account, credential_binding=credential_binding,
        wait=None)
    annual = _is_annual(credential_binding)
    support = role != "manager" and (labels or {}).get("row") == "RESEARCH.explain"
    # The stored lane already reads this exact login's OAuth meter for extra-usage entitlement. Support must also
    # see its current subscription windows, including when no native frame has arrived on that login yet.
    meter_now = time.time() if now is None else now
    meter = (_quota_usage(selected_account() if account is None else account, meter_now)
             if support and not annual else None)
    snap = (_annual_guard_snapshot(rows, account or {}, credential_binding, now) if annual else
            quota_snapshot(rows, now, account=account, include_extra_usage=True, usage_reading=meter))
    out(quota_line(snap))
    seven = settings["claude_quota_seven_day"]
    fallback = "use the cast row's fallback (INIT's 429 rule), or wait for the reset"
    if snap.get("status_unknown"):
        out(f"⚠️  Max quota guard: rate-limit status {snap.get('status')!r} is not one this code knows; not counted as "
            "exhausted (the utilization lines still apply)")
    problems: list[str] = []
    if snap.get("exhausted"):
        problems.append(f"Max quota exhausted ({snap.get('type') or '?'}), resets "
                        f"{hhmm(snap.get('resets_at'))}")
    util = (snap.get("windows") or {}).get("seven_day", {}).get("utilization")
    if isinstance(util, (int, float)) and util >= seven:
        problems.append(f"Max quota high: seven-day utilization {util:.0%} ≥ {seven:.0%}")
    if support:
        if meter and _frame_belongs_to(meter.get("account") or {}, snap.get("account") or {}):
            from oc_usage import _current_claude_windows
            current = _current_claude_windows(meter, meter_now)
            if current.get("ok") and not current.get("stale"):
                for window in current.get("windows") or []:
                    kind, percent = window.get("kind"), window.get("percent")
                    if (kind in ("weekly_all", "seven_day", "five_hour")
                            and window.get("scope") in (None, "account") and window.get("model") is None
                            and type(percent) in (int, float)
                            and percent >= (100 if kind == "five_hour" else seven * 100)):
                        problems.append(f"report support has no {kind} subscription room on the selected login "
                                        f"({percent:g}% from its current usage meter)")
        if snap.get("using_overage"):
            problems.append("report support cannot use paid extra usage; that allowance is for Managers")
        five = (snap.get("windows") or {}).get("five_hour", {}).get("utilization")
        if isinstance(five, (int, float)) and five >= 1:
            problems.append("report support has no five-hour subscription room")
    if snap.get("extra_usage_covers_limit") and not support:
        problems = []
    elif (snap.get("using_overage") or problems) and snap.get("extra_usage_state") in ("disabled", "exhausted"):
        journal_guard_refusal("quota", f"Max quota guard: extra usage unavailable ({snap.get('extra_usage_reason')})",
                              role=role, account=account, follow_up=follow_up)
        raise SeatError("❌ Max quota guard: extra usage unavailable (" + str(snap.get("extra_usage_reason"))
                        + f"); no {'follow-up' if follow_up else 'new Claude seat'}. " + fallback, EXIT_QUOTA)
    if problems and follow_up and not support:
        out(f"⚠️  {'; '.join(problems)}: a follow-up to a running seat is never refused for quota "
            "(a capacity error is continued automatically after the reset)")
    elif problems:
        journal_guard_refusal("quota", problems[0], role=role, account=account, follow_up=follow_up)
        raise SeatError(f"❌ {problems[0]}; no new Claude seat: " + fallback, EXIT_QUOTA)
    # The cap's population (Dan's ruling D5): roles worker · helper · base, busy by seat_busy, less the follow-up itself
    # and less Conductor forks (counted_seat).
    busy = [r for r in (records if records is not None else busy_sessions(host))
            if counted_seat(r) and r.get("execution_id") != exclude and seat_busy(r)]
    cap = settings["claude_max_seats"]
    if role in SEAT_ROLES and not conductor_fork(labels) and len(busy) >= cap:
        raise seat_cap_refusal(busy, cap, role=role, account=account)
    return {"quota": snap, "busy_seats": len(busy), "cap": cap}
