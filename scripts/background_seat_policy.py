"""Dan's temporary hard-coded exclusion: standing and background work never uses Neon.

This is a launch policy, not the future standing-agent registry. It neither stops
existing sessions nor changes boom gatherers/answerers (protected by H2's Neon start
gate and `neon_switch quiet`/`drain`), ordinary program workers, Conductors or human
Manager conversations.
"""
from __future__ import annotations


BACKGROUND_ROLES = frozenset({
    "inbox", "inbox agent", "allocator", "allocator agent", "watch", "desk", "proxy", "claim-writer", "desk-proxy",
    "engine-daily", "fleet-optimizer", "wall-clock optimizer", "wallclock optimizer", "fleet optimizer", "tower", "the tower",
    "test analyst", "test sidecar", "sidecar", "parallelization sidecar",
    "boom finder", "delete-reviewer",
    "background helper",
})


def is_neon(*, agent: str | None = None, model=None) -> bool:
    """Recognize native aliases and actual model references without any live reads."""
    if isinstance(model, dict):
        model = f"{model.get('providerID', '')}/{model.get('id', '')}"
    ref = str(model or "").strip().lower().split("#", 1)[0]
    if ref.startswith("antigravity/") or ref.rsplit("/", 1)[-1] in {
        "gemini-4-neon", "neon", "neon-xhigh", "quick-neon-xhigh", "neon-high", "quick-neon-high",
    }:
        return True
    if agent:
        from oc_backend import SeatError, agent_front_matter, native_quick_worker
        native = native_quick_worker(agent)
        if native and native.get("backend") == "antigravity":
            return True
        if not ref:
            try:
                return is_neon(model=agent_front_matter(agent).get("model"))
            except (SeatError, OSError, UnicodeError):
                return False  # Existing agent admission still owns an unreadable or unknown name.
    return False


def background_role(*, standing_role=None, row=None, launcher=None, role=None) -> str | None:
    """Identify the existing standing and automatic launch stamps, not prompt prose."""
    standing = str(standing_role or "").strip().lower()
    if standing and standing not in {"conductor", "primary"}:
        return standing
    named = str(role or "").strip().lower().replace("_", " ").replace("-", " ")
    if named in {value.replace("-", " ") for value in BACKGROUND_ROLES}:
        return named
    code = str(row or "").strip()
    if code == "MGR_TOOL" or (code.startswith("MGR_TOOL.") and code != "MGR_TOOL.boom") or code in {
        "ANALYST.wallclock", "ANALYST.tower", "ANALYST.test_analyst",
    }:
        return code
    if code in {"HELPER.Manager tools and relays", "HELPER.Analysts"}:
        return code
    source = str(launcher or "").strip()
    if source.startswith(("oc_optimizer.", "oc_standing.", "memory.")) or (
        source.startswith("oc_view.") and source not in {"oc_view.research", "oc_view.answer"}
    ):
        return source
    return None


# @beacon[
#   id=background-seat-policy@check_launch,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Refuse Neon aliases and actual Antigravity models for standing and background role row or launcher stamps (inbox, allocator, watch, optimizer, Tower, Desk/memory, automatic Desk report, boom finder/helper, sealed writer) before any launch effects; independent of posture closures and editable ladders. Boom gatherers and boom answerers (MGR_TOOL.boom, oc_view.research, oc_view.answer), ordinary program workers, Conductors and human Managers are allowed on Neon.,
# ]
def check_launch(*, agent=None, model=None, standing_role=None, row=None, launcher=None, role=None) -> None:
    """Raise before starting Neon background work; no override or posture bypass."""
    background = background_role(standing_role=standing_role, row=row, launcher=launcher, role=role)
    if background and is_neon(agent=agent, model=model):
        raise ValueError(
            f"Neon is forbidden for standing or background role {background}: "
            "Dan's explicit instruction, December 7, 2026. Choose any non-Neon seat. Nothing started."
        )


def check_record(record: dict) -> None:
    """Apply the same policy to a retained native execution before a new generation or background follow-up."""
    from oc_stamp import read_launch_stamp
    labels = record.get("labels") or {}
    stamp = read_launch_stamp(labels) or {}
    check_launch(agent=record.get("agent"), model="antigravity/gemini-4-neon",
                 standing_role=labels.get("standing_role") or (
                     "standing" if labels.get("lifetime_class") == "standing" else None), row=stamp.get("row"),
                 launcher=stamp.get("launcher"), role=labels.get("memory_role") or labels.get("kind"))
