"""The model A/B at the 11:42 cut ([ap:LE090B]): the study worker's history rebuilt without thinking, then one model
writes the next step.

    bash replay_box/box.sh models kit [--keys anthropic opencode-go ...]    rebuild (or recheck) the history; stage keys
    bash replay_box/box.sh models capture --arm gpt-max --run cap-gpt-max   the first request, nothing sent upstream
    bash replay_box/box.sh models diff cap-gpt-max cap-opus-xhigh ...       the first requests, arm against arm
    bash replay_box/box.sh models run --arm gpt-max --run gpt-max-1 [--dry]  one replay
    bash replay_box/box.sh models gather RUN [RUN ...]                      (re)write a run's grader packet and usage
    bash replay_box/box.sh models sandbox --run r2-sandbox                  where the run can write, checked in a box

Run it in a scratch root of its own (`REPLAY_ROOT=…/oc-scratch/opencode-companion/model-ab-1142`): its kit is a copy
of the late-cut kit plus the rebuilt history and the provider keys, and its runs never touch the A/B replay's.
Round 2 ([ap:HF67P7]) adds an arm per model Dan named, each at the highest level its route accepts; a fallback route is
an arm of its own (`arm@route`), used only when the first route refuses. Round 3 ([ap:MU0691]) adds 15 arms through
OpenRouter (Dan's choice), each at the highest level OpenCode's catalog offers there. The proxy now also records every
response as relayed beside its request (requests/NNNN.response), so a run keeps each call's raw stream, OpenRouter's
own billed cost (`billed`) and, in out/reasoning.md, every readable reasoning part after #54 (`reasoning_kept`).

Dan's ruling (Manager-Session-328): the history up to the cut is rebuilt the same way for every model, GPT included.
`rebuild_messages` takes messages #0–#53 of the worker's session and removes every reasoning part and every
provider-native field: the OpenAI response ids and service tier on each turn, the call item ids and the custom-tool
flag on each tool part, and with the reasoning parts their encrypted content. User, synthetic and tool parts are kept
byte for byte otherwise. Every run imports that one file (the original model ids kept on the history; with no native
field left, OpenCode's same-model replay has nothing to replay), sets the session's model to its arm's, and delivers
#54 verbatim. Only the model changes. OpenCode then lowers the same history into each provider's own wire format;
`models diff` shows, request against request, what each provider received.

The box's OpenCode never holds a provider key: it holds a placeholder credential, and the box's proxy sends the staged
key (kit/secrets/key-<provider>) to that provider's host (proxy_run --provider-keys). ChatGPT uses the box's own grant,
kept fresh by the one refresher (`box.sh refresher`), as in the A/B replay.
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import shlex
import sys
import time
from collections import Counter
from pathlib import Path

from replay_box import box
from replay_box.common import KIT, RUNS, OpenCodeAPI, read_json, sha256_file, write_json, write_private

CUT = KIT / "session/worker-cut53.json"
REBUILT = KIT / "session/worker-cut53-rebuilt.json"
REBUILD_REPORT = KIT / "session/rebuild-report.json"

# The arms: one model each, the same rebuilt history and #54. GPT stays on the standard tier, as the A/B replay's
# Option 1 ran (contract [ap:N83ZMV] line 2); DeepSeek's Go route first, its CAST outage fallbacks only on an outage.
MODEL_ARMS = {
    "gpt-max": {"providerID": "openai", "id": "gpt-6.2-sol", "variant": "max"},
    "opus-xhigh": {"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "xhigh"},
    "gpt-high": {"providerID": "openai", "id": "gpt-6.2-sol", "variant": "high"},
    "ds-max": {"providerID": "opencode-go", "id": "deepseek-v4.1-flash", "variant": "max"},
    "gpt-medium": {"providerID": "openai", "id": "gpt-6.2-sol", "variant": "medium"},
    "ds-max-ollama": {"providerID": "ollama-cloud", "id": "deepseek-v4.1-flash", "variant": "max"},
    "ds-max-cmdcode": {"providerID": "commandcode", "id": "deepseek/deepseek-v4.1-flash", "variant": "max"},
    "ds-max-opendesign": {"providerID": "opendesign", "id": "deepseek-v4.1-flash", "variant": "max"},
    # round 2 ([ap:HF67P7]): Dan's subscriptions only, each model at the highest level its route offers (Grok and Qwen
    # stop at xhigh, Hy4 at high); GPT on the standard tier. `arm@route` is the next route, used only on a refusal.
    "grok47-max": {"providerID": "opencode-go", "id": "grok-4.7", "variant": "xhigh"},
    "grok47-max@cmdcode": {"providerID": "commandcode", "id": "xai/grok-4.7", "variant": "xhigh"},
    "kimi31-max": {"providerID": "ollama-cloud", "id": "kimi-k3.1-pro", "variant": "max"},
    "kimi31-max@go": {"providerID": "opencode-go", "id": "kimi-k3.1-pro", "variant": "max"},
    "kimi31-max@kimicode": {"providerID": "kimi-code-plan-global", "id": "k3.1-pro", "variant": "max"},
    "qwen4-max": {"providerID": "opencode-go", "id": "qwen4-max", "variant": "xhigh"},
    "glm54-max": {"providerID": "zai-coding-plan", "id": "glm-5.4", "variant": "max"},
    "glm53flash-max": {"providerID": "zai-coding-plan", "id": "glm-5.3-flash", "variant": "max"},
    "dsv4pro-max": {"providerID": "ollama-cloud", "id": "deepseek-v4-pro", "variant": "max"},
    "dsv4pro-max@go": {"providerID": "opencode-go", "id": "deepseek-v4-pro", "variant": "max"},
    "hy4-max": {"providerID": "ollama-cloud", "id": "hy4", "variant": "high"},
    "hy4-max@go": {"providerID": "opencode-go", "id": "hy4", "variant": "high"},
    "astra62-high": {"providerID": "openai", "id": "gpt-6.2-astra", "variant": "high"},
    "sol61-high": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"},
    "sol56-high": {"providerID": "openai", "id": "gpt-5.6-sol", "variant": "high"},
    "astra6-medium": {"providerID": "openai", "id": "gpt-6-astra", "variant": "medium"},
    # Meta Muse Spark Open, not Meta's premier model: a comparison arm the Conductor added, run last
    "musesparkopen-max": {"providerID": "ollama-cloud", "id": "muse-spark-open", "variant": "max"},
    # Thinking Machines Inkling 2 Small, the Manager's ruling (Manager-Session-329): run after Muse Spark Open
    "inkling2small": {"providerID": "ollama-cloud", "id": "inkling-2-small", "variant": "max"},
    # round 3 ([ap:MU0691], DECISION [ap:CGEI56]): 15 arms through OpenRouter, Dan's choice, each at the highest level
    # OpenCode's catalog offers for it there (read 2026-11-26). Grok keeps round 2's arm name with its route after @.
    "haiku55-max": {"providerID": "openrouter", "id": "anthropic/claude-haiku-5.5", "variant": "max"},
    "minimaxm3-max": {"providerID": "openrouter", "id": "minimax/minimax-m3", "variant": "thinking"},
    "mimo26pro-max": {"providerID": "openrouter", "id": "xiaomi/mimo-v2.6-pro", "variant": "thinking"},
    "mistrallarge4-max": {"providerID": "openrouter", "id": "mistralai/mistral-large-4-0", "variant": "high"},
    "mistralmedium35-max": {"providerID": "openrouter", "id": "mistralai/mistral-medium-3-5", "variant": "high"},
    "qwen4max-max": {"providerID": "openrouter", "id": "qwen/qwen4-max", "variant": "xhigh"},
    "grok47-max@openrouter": {"providerID": "openrouter", "id": "x-ai/grok-4.7", "variant": "xhigh"},
    "gemini4hydrogen-max": {"providerID": "openrouter", "id": "google/gemini-4-hydrogen", "variant": "xhigh"},
    "gemini4argon-max": {"providerID": "openrouter", "id": "google/gemini-4-argon", "variant": "high"},
    "gemini4carbon-max": {"providerID": "openrouter", "id": "google/gemini-4-carbon", "variant": "high"},
    "gemini4neon-max": {"providerID": "openrouter", "id": "google/gemini-4-neon", "variant": "xhigh"},
    "sonnet55-max": {"providerID": "openrouter", "id": "anthropic/claude-sonnet-5.5", "variant": "max"},
    "musewonder-max": {"providerID": "openrouter", "id": "meta/muse-wonder", "variant": "max"},
    # DECISION [ap:CGEI56] Addendum 1 (Dan, ~10:55 UTC): two more, the round is 15 arms; MiniMax M3 stays beside M3.1
    "beam-max": {"providerID": "openrouter", "id": "reflection/beam-1.0-501b-a23b", "variant": "max"},
    "minimaxm31flash-max": {"providerID": "openrouter", "id": "minimax/minimax-m3.1-flash", "variant": "max"},
    # DECISION [ap:5QTHWD] (Dan, ~11:15 UTC): Claude Opus 5.5 at max, high and medium on round 1's Anthropic API route,
    # beside round 1's opus-xhigh: only the level (output_config.effort) differs
    "opus-max": {"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "max"},
    "opus-high": {"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "high"},
    "opus-medium": {"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "medium"},
    # DECISION [ap:CGEI56] Addendum 2 (Dan, 2026-11-27): GPT-6 Astra at high on the box's ChatGPT grant, standard tier,
    # as round 2's astra62-high with only the model changed (round 2's astra6-medium stays as it is)
    "astra6-high": {"providerID": "openai", "id": "gpt-6-astra", "variant": "high"},
    # round 3's omitted arm (DECISION [ap:CGEI56] Addendum 1; [ap:DSDNC6] still owed it), run after Go's monthly pool
    # reset 2026-12-10 18:16 UTC: Meituan LongCat 2.5 on OpenCode Go. Its Go card offers reasoning as a toggle only
    # (`effort_updates: false`) and the catalog lists no variants, so there is no level to name: reasoning is on by
    # default, and that default is the highest level the route accepts. `variant: None` means the session's model is
    # sent without one, exactly as a person selecting the model gets it.
    "longcat25-max": {"providerID": "opencode-go", "id": "longcat-2.5", "variant": None},
}
_TOP = "the highest level OpenCode's catalog offers it on OpenRouter"
ARM_NOTES = {"musesparkopen-max": "Meta Muse Spark Open, not Meta's premier model",       # carried on every run label
             "inkling2small": "Thinking Machines Inkling 2 Small: suggested by the legality piece [ap:2QUB8I], "
                              "not named by Dan",
             "minimaxm3-max": f"thinking: {_TOP} (its levels: none, thinking)",
             "mimo26pro-max": f"thinking: {_TOP} (its levels: none, thinking)",
             "mistrallarge4-max": f"high: {_TOP} (its levels: low, medium, high)",
             "mistralmedium35-max": f"high: {_TOP} (its levels: none, high)",
             "qwen4max-max": f"xhigh: {_TOP} (its levels: none, low, high, xhigh)",
             "grok47-max@openrouter": f"xhigh: {_TOP} (its levels: low, medium, high, xhigh)",
             "gemini4hydrogen-max": f"xhigh: {_TOP} (its levels: low, medium, high, xhigh)",
             "gemini4argon-max": f"high: {_TOP} (its levels: low, medium, high)",
             "gemini4carbon-max": f"high: {_TOP} (its levels: low, medium, high)",
             "gemini4neon-max": f"xhigh: {_TOP} (its levels: low, medium, high, xhigh)",
             "longcat25-max": "thinking: its route offers no levels at all (Go's card: reasoning supported, "
                              "toggle only, effort_updates false; the catalog lists no variants), so reasoning is "
                              "on by default and that default is its highest"}
# provider → (upstream host, auth header) for the static keys the box's proxy substitutes
KEYED = {
    "anthropic": ("api.anthropic.com", "x-api-key"),
    "opencode-go": ("opencode.ai", "authorization"),
    "ollama-cloud": ("ollama.com", "authorization"),
    "commandcode": ("api.commandcode.ai", "authorization"),
    "opendesign": ("amr-link.open-design.ai", "authorization"),
    "zai-coding-plan": ("api.z.ai", "authorization"),
    "kimi-code-plan-global": ("api.kimi.ai", "authorization"),
    "openrouter": ("openrouter.ai", "authorization"),
}
ROUNDS = {"r2-": "; round 2 [ap:HF67P7]", "r3-": "; round 3 [ap:MU0691]"}     # a run's name prefix → its study label
# USD per million tokens: fresh input, cached input, cache write, output (reasoning included). Claude and DeepSeek
# are the box catalog's own prices; the GPT rows are the Rate Card's Standard [ap:I7KY90], their long rate above 272K
# input (GPT-5.6 Sol, not on the card, at OpenAI's list as the box catalog's Command Code entry gives it). A model not
# listed here is priced from its own catalog entry, the context tier included (the run's out/model-entry.json).
PRICES = {
    ("anthropic", "claude-opus-5-5"): ((4.0, 0.20, 5.0, 20.0), None),
    ("opencode-go", "deepseek-v4.1-flash"): ((0.15, 0.003, 0.0, 0.60), None),
    ("openai", "gpt-6.2-sol"): ((2.0, 0.10, 0.0, 10.0), (4.0, 0.20, 0.0, 15.0)),
    ("openai", "gpt-6.2-astra"): ((8.0, 0.40, 0.0, 40.0), (16.0, 0.80, 0.0, 60.0)),
    ("openai", "gpt-6.1-sol"): ((2.0, 0.10, 0.0, 10.0), (4.0, 0.20, 0.0, 15.0)),
    ("openai", "gpt-6-astra"): ((10.0, 1.0, 0.0, 50.0), (20.0, 2.0, 0.0, 75.0)),
    ("openai", "gpt-5.6-sol"): ((5.0, 0.50, 0.0, 30.0), (10.0, 1.0, 0.0, 45.0)),
    ("opencode-go", "longcat-2.5"): ((0.30, 0.006, 0.0, 1.20), None),   # Go's own model card and models.dev, 12-10
}
LONG_CONTEXT = 272_000
USD_PER_CHATGPT_POINT = (12.0, 14.0)
MODEL_PATHS = ("/v1/messages", "/v1/responses", "/chat/completions")


# --- the rebuilt history ---------------------------------------------------------------------------------------
# @beacon[
#   id=oc-replay-box@models.rebuild_messages,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Dan's ruling: the cut history without thinking, the same for every model; drops every reasoning part and every provider-native field (response ids, call item ids, the custom flag, encrypted reasoning) and keeps all else byte for byte.,
# ]
def rebuild_messages(messages: list) -> tuple[list, dict]:
    """Messages #0–#53 without any reasoning part or provider-native field; everything else unchanged."""
    out, removed = [], Counter()
    for m in messages:
        m = copy.deepcopy(m)
        if "native" in m:
            removed[f"{m.get('type')}.native"] += 1
            del m["native"]
        if isinstance(m.get("content"), list):
            kept = []
            for p in m["content"]:
                if p.get("type") == "reasoning":
                    removed["reasoning parts"] += 1
                    removed["reasoning text characters"] += len(p.get("text") or "")
                    if (p.get("native") or {}).get("reasoningEncryptedContent"):
                        removed["encrypted reasoning items"] += 1
                    continue
                if "native" in p:
                    removed[f"{p.get('type')} part native"] += 1
                    if (p["native"] or {}).get("custom"):
                        removed["custom-tool flags"] += 1
                    del p["native"]
                kept.append(p)
            m["content"] = kept
        out.append(m)
    return out, dict(removed)


def check_rebuilt(original: list, rebuilt: list) -> dict:
    """The rebuilt history against the original: what is gone, and that nothing else changed."""
    text = json.dumps(rebuilt, ensure_ascii=False)
    leftovers = {k: text.count(k) for k in ('"native"', "reasoningEncryptedContent", '"itemId"', '"responseId"',
                                            '"type": "reasoning"', '"type":"reasoning"')}
    same = len(original) == len(rebuilt)
    for a, b in zip(original, rebuilt):
        a = copy.deepcopy(a)
        a.pop("native", None)
        if isinstance(a.get("content"), list):
            a["content"] = [{k: v for k, v in p.items() if k != "native"} for p in a["content"]
                            if p.get("type") != "reasoning"]
        same = same and a == b
    return {"messages": [len(original), len(rebuilt)], "leftovers": leftovers,
            "visible_parts_unchanged": same, "clean": same and not any(leftovers.values())}


def build_rebuilt() -> dict:
    """Write the rebuilt history once; when it exists, rebuild it in memory and prove the file holds exactly those
    bytes, leaving it (and its report) untouched, so every later arm imports the file the earlier arms did."""
    cut = read_json(CUT)
    rebuilt, removed = rebuild_messages(cut["messages"])
    check = check_rebuilt(cut["messages"], rebuilt)
    if not check["clean"]:
        raise SystemExit(f"the rebuilt history is not clean: {json.dumps(check)}")
    data = (json.dumps({"info": cut["info"], "messages": rebuilt}, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if REBUILT.exists():
        if REBUILT.read_bytes() != data:
            raise SystemExit(f"{REBUILT} differs from a fresh rebuild of {CUT}: refusing to replace it")
        report = read_json(REBUILD_REPORT) if REBUILD_REPORT.exists() else {}
        return {**report, "removed": removed, "check": check, "rebuilt_sha256": sha256_file(REBUILT),
                "kept": "the existing file, byte for byte a fresh rebuild (not rewritten)"}
    write_private(REBUILT, data)
    report = {"source": str(CUT), "source_sha256": sha256_file(CUT), "rebuilt": str(REBUILT),
              "rebuilt_sha256": sha256_file(REBUILT), "removed": removed, "check": check,
              "first": cut["messages"][0]["id"], "last": cut["messages"][-1]["id"],
              "built": time.strftime("%Y-%m-%d %H:%M:%S %Z")}
    write_json(REBUILD_REPORT, report)
    return report


def freeze_quick_worker() -> dict:
    """The quick-worker folder as of the cut (Option 3's revision, cd1ecfc8: what the original and round 1 saw) in
    the kit, bound read-only in place of the live one. The live AGENTS.md gained the frozen-page lines at 13:01 EST
    on 11-25, after round 1, and reached the system prompt of every box that bound it."""
    from replay_box.option3_kit import QUICK_WORKER_REV
    quick = KIT / "quick-worker"
    if not quick.is_dir():
        box.git("init", "-q", str(quick))
        box.git("fetch", "-q", "--no-tags", str(box.QUICK_WORKER), QUICK_WORKER_REV, cwd=quick)
        box.git("checkout", "-qb", "main", QUICK_WORKER_REV, cwd=quick)
        (quick / ".git/FETCH_HEAD").unlink()
    head = box.git("rev-parse", "HEAD", cwd=quick).strip()
    if head != QUICK_WORKER_REV or box.git("status", "--porcelain", cwd=quick).strip():
        raise SystemExit(f"{quick} is not a clean checkout of {QUICK_WORKER_REV} (HEAD {head})")
    return {"quick_worker": str(quick), "commit": head, "agents_md_sha256": sha256_file(quick / "AGENTS.md")}


def stage_keys(providers: list[str]) -> dict:
    """Copy each provider's one active static key from the live OpenCode into the kit; never print or activate one."""
    raw = OpenCodeAPI.live().get("/api/credential")
    items = raw.get("data", raw) if isinstance(raw, dict) else raw
    staged = {}
    for prov in providers:
        rows = [r for r in items if r.get("integrationID") == prov and r.get("active")
                and (r.get("value") or {}).get("type") == "key" and (r["value"].get("key"))]
        if len(rows) != 1:
            staged[prov] = f"not staged: {len(rows)} active static keys"
            continue
        write_private(KIT / f"secrets/key-{prov}", rows[0]["value"]["key"] + "\n")
        staged[prov] = "staged"
    return staged


# --- inside the box (called by inside.py) ----------------------------------------------------------------------
def write_provider_keys(run: box.Run) -> Path:
    """The proxy's host → (header, key file) table for the keys staged in the kit; paths only, no secret."""
    table = {host: {"header": header, "file": str(KIT / f"secrets/key-{prov}")}
             for prov, (host, header) in KEYED.items() if (KIT / f"secrets/key-{prov}").is_file()}
    return write_json(run.out / "provider-keys.json", table)


def catalog_entry(run: box.Run, api: OpenCodeAPI, arm: str) -> dict:
    """The arm's model as the box's own OpenCode lists it (levels, limits, prices), kept as out/model-entry.json; an
    arm whose model or level the box's catalog does not offer stops here, before anything is sent. An arm with no
    variant asks for no level (LongCat 2.5: reasoning on by default, the route offering no levels at all)."""
    model = MODEL_ARMS[arm]
    end, entry, code = time.time() + 300, None, None
    while entry is None and time.time() < end:
        # 503 while the box's OpenCode loads its catalog, and a 200 can come before every provider's models are in
        # (hy4 was missing from one at 17:29 EST on 11-25 while Ollama served it): ask until the model shows up
        try:
            code, listing = api.call("GET", "/api/model", timeout=120)
        except OSError:
            code, listing = None, None
        rows = listing.get("data", listing) if isinstance(listing, dict) else (listing or [])
        entry = next((m for m in rows if isinstance(m, dict) and m.get("providerID") == model["providerID"]
                      and m.get("id") == model["id"]), None) if code == 200 else None
        if entry is None:
            time.sleep(3)
    if entry is None:
        raise RuntimeError(f"the box's catalog has no {model['providerID']}/{model['id']} (GET /api/model → {code})")
    levels = [v.get("id") for v in entry.get("variants") or []]
    if model.get("variant") is not None and model["variant"] not in levels:
        raise RuntimeError(f"{model['providerID']}/{model['id']} offers the levels {levels}, not {model['variant']}")
    write_json(run.out / "model-entry.json", entry)
    return entry


def session_model(arm: str) -> dict:
    """The arm as the session's model: provider and id, and the level only when its route has one to name."""
    return {k: v for k, v in MODEL_ARMS[arm].items() if v is not None}


def import_rebuilt(run: box.Run, api: OpenCodeAPI, arm: str) -> str:
    """The same credentials in every arm (the box grant, placeholders for the keyed providers), the one rebuilt
    history, and the session's model set to the arm's from the first request on."""
    from replay_box.inside import box_credentials
    creds = box_credentials()
    for prov in KEYED:
        if (KIT / f"secrets/key-{prov}").is_file():
            creds.append({"id": f"cred_replay_{prov.replace('-', '_')}", "integrationID": prov, "label": "API key",
                          "value": {"type": "key", "key": f"private-{prov}-route"}})
    for c in creds:
        code, r = api.call("POST", "/api/credential", {**c, "activate": True})
        if code >= 400 and code != 409:
            raise RuntimeError(f"credential registration ({c['integrationID']}) → {code}: {str(r)[:300]}")
    catalog_entry(run, api, arm)
    cut = read_json(REBUILT)
    info = dict(cut["info"])
    info["model"] = session_model(arm)
    code, r = api.call("POST", "/api/experimental/session/import",
                       {"info": info, "messages": cut["messages"], "location": {"directory": str(box.QUICK_WORKER)}},
                       timeout=600)
    if code >= 400:
        raise RuntimeError(f"session import → {code}: {str(r)[:600]}")
    sid = r["data"]["id"]
    session = api.get(f"/api/session/{sid}")
    msgs = api.messages(sid)
    write_json(run.out / "imported.json", {
        "sid": sid, "arm": arm, "history": str(REBUILT), "history_sha256": sha256_file(REBUILT),
        "agent": (session.get("data") or session).get("agent"), "model": (session.get("data") or session).get("model"),
        "messages": len(msgs), "last": msgs[-1].get("id") if msgs else None,
        "credentials": sorted(c["integrationID"] for c in creds)})
    return sid


def first_model_request(run: box.Run) -> dict | None:
    """The first recorded request to a model endpoint (proxy_run --record-all's index), if any."""
    index = run.out / "requests/index.jsonl"
    if not index.exists():
        return None
    for line in index.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if any(row.get("path", "").endswith(p) for p in MODEL_PATHS):
            return row
    return None


def await_first_request(run: box.Run, timeout_s: int = 300) -> bool:
    end = time.time() + timeout_s
    while time.time() < end:
        if first_model_request(run):
            return True
        time.sleep(1)
    return False


# --- what each provider received: one canonical form for three wire formats -----------------------------------
def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") in
                       ("text", "input_text", "output_text"))
    return ""


def _args(raw) -> object:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


def wire_format(path: str) -> str:
    return ("responses" if path.endswith("/v1/responses") else "messages" if path.endswith("/v1/messages")
            else "chat")


def canonical(body: dict, fmt: str) -> dict:
    """System text, the event sequence (user text, call, result, assistant text, reasoning) and the tool table, from an
    OpenAI Responses (`responses`), Anthropic Messages (`messages`) or Chat Completions (`chat`) body."""
    system, events, tools = [], [], {}
    if fmt == "responses":
        for it in body["input"]:
            kind = it.get("type") or "message"
            if kind == "message" and it.get("role") in ("developer", "system"):
                content = it.get("content")
                system += ([c.get("text", "") for c in content if isinstance(c, dict)] if isinstance(content, list)
                           else [content or ""])
            elif kind == "message" and it.get("role") == "user":
                events.append(["user", _text(it.get("content"))])
            elif kind == "message":
                events.append(["assistant", _text(it.get("content"))])
            elif kind == "function_call":
                events.append(["call", it.get("call_id"), it.get("name"), _args(it.get("arguments"))])
            elif kind == "custom_tool_call":
                events.append(["call", it.get("call_id"), it.get("name"), {"patchText": it.get("input")}])
            elif kind in ("function_call_output", "custom_tool_call_output"):
                events.append(["result", it.get("call_id"), _text(it.get("output"))])
            elif kind == "reasoning":
                events.append(["reasoning", bool(it.get("encrypted_content"))])
            else:
                events.append(["other", kind])
        for t in body.get("tools") or []:
            tools[t.get("name") or t.get("type")] = t.get("parameters") or t.get("format") or {}
    elif fmt == "messages":
        sysv = body.get("system")
        system += ([b.get("text", "") for b in sysv if isinstance(b, dict)] if isinstance(sysv, list) else [sysv or ""])
        for m in body["messages"]:
            content = m.get("content")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            for c in blocks:
                t = c.get("type")
                if t == "text":
                    events.append([m["role"] if m["role"] == "user" else "assistant", c.get("text", "")])
                elif t == "tool_use":
                    events.append(["call", c.get("id"), c.get("name"), c.get("input")])
                elif t == "tool_result":
                    events.append(["result", c.get("tool_use_id"), _text(c.get("content"))])
                elif t in ("thinking", "redacted_thinking"):
                    events.append(["reasoning", t])
                else:
                    events.append(["other", t])
        for t in body.get("tools") or []:
            tools[t.get("name")] = t.get("input_schema") or {}
    else:
        for m in body.get("messages") or []:
            role = m.get("role")
            if role == "system":
                system.append(_text(m.get("content")))
            elif role == "user":
                events.append(["user", _text(m.get("content"))])
            elif role == "assistant":
                if m.get("reasoning_content"):
                    events.append(["reasoning", "reasoning_content"])
                if _text(m.get("content")):
                    events.append(["assistant", _text(m.get("content"))])
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    events.append(["call", tc.get("id"), fn.get("name"), _args(fn.get("arguments"))])
            elif role == "tool":
                events.append(["result", m.get("tool_call_id"), _text(m.get("content"))])
        for t in body.get("tools") or []:
            fn = t.get("function") or {}
            tools[fn.get("name")] = fn.get("parameters") or {}
    options = {k: v for k, v in body.items() if k not in ("input", "messages", "system", "tools")}
    return {"system": "\n".join(s for s in system if s), "events": events, "tools": tools, "options": options}


def _merge_user(events: list) -> list:
    """Consecutive user texts as one (Anthropic folds adjacent user turns into one message)."""
    out = []
    for e in events:
        if e[0] == "user" and out and out[-1][0] == "user":
            out[-1] = ["user", out[-1][1] + "\n" + e[1]]
        else:
            out.append(list(e))
    return out


def compare(ref: dict, other: dict) -> dict:
    """What differs between two canonical requests, beyond the wire format."""
    a, b = _merge_user(ref["events"]), _merge_user(other["events"])
    kinds = lambda ev: Counter(e[0] for e in ev)
    rows, mism, id_mism = [], 0, 0
    for i, (x, y) in enumerate(zip(a, b)):
        if x[0] != y[0]:
            mism += 1
            rows.append({"at": i, "ref": json.dumps(x, ensure_ascii=False)[:240],
                         "other": json.dumps(y, ensure_ascii=False)[:240]})
            continue
        same = (x[1] == y[1]) if x[0] in ("user", "assistant") else \
            (x[2:] == y[2:]) if x[0] == "call" else (x[2] == y[2]) if x[0] == "result" else True
        if x[0] in ("call", "result") and x[1] != y[1]:
            id_mism += 1
        if not same:
            mism += 1
            rows.append({"at": i, "kind": x[0], "ref": json.dumps(x, ensure_ascii=False)[:240],
                         "other": json.dumps(y, ensure_ascii=False)[:240]})
    sys_diff = [l for l in difflib.unified_diff(ref["system"].splitlines(), other["system"].splitlines(), lineterm="",
                                                n=0) if l[:1] in "+-" and not l.startswith(("+++", "---"))]
    common = set(ref["tools"]) & set(other["tools"])
    return {
        "event_counts": [dict(kinds(a)), dict(kinds(b))],
        "events_compared": min(len(a), len(b)), "length_equal": len(a) == len(b),
        "mismatches": mism, "call_id_differences": id_mism, "mismatch_rows": rows[:12],
        "system_chars": [len(ref["system"]), len(other["system"])], "system_diff_lines": sys_diff[:40],
        "tools_only_in_ref": sorted(set(ref["tools"]) - set(other["tools"])),
        "tools_only_in_other": sorted(set(other["tools"]) - set(ref["tools"])),
        "common_tool_schemas_differing": sorted(t for t in common if ref["tools"][t] != other["tools"][t]),
    }


def _capture_body(name: str) -> tuple[dict, bytes, str]:
    run = box.Run(name)
    row = first_model_request(run)
    if not row:
        raise SystemExit(f"{name}: no model request was captured")
    raw = (run.out / f"requests/{row['n']:04d}.json").read_bytes()
    return row, raw, read_json(run.out / "run-label.json")["arm"]


def cmd_diff(names: list[str]) -> int:
    """Each capture against the first (the control): raw bytes where the wire format is the same, the canonical
    form for every pair."""
    caps = [(n, *_capture_body(n)) for n in names]
    ref_name, ref_row, ref_raw, ref_arm = caps[0]
    ref_body = json.loads(ref_raw)
    ref_c = canonical(ref_body, wire_format(ref_row["path"]))
    report = {"reference": {"run": ref_name, "arm": ref_arm, "path": ref_row["path"], "bytes": len(ref_raw),
                            "options": ref_c["options"]}, "pairs": {}}
    ok = True
    for name, row, raw, arm in caps[1:]:
        body = json.loads(raw)
        c = canonical(body, wire_format(row["path"]))
        pair = {"run": name, "arm": arm, "path": row["path"], "bytes": len(raw), "options": c["options"]}
        if row["path"] == ref_row["path"]:
            paths = [(p, str(x)[:120], str(y)[:120]) for p, x, y in _walk(ref_body, body)]
            pair["raw_differing_paths"] = paths[:20]
            pair["raw_differing_path_count"] = len(paths)
        pair["canonical"] = compare(ref_c, c)
        good = pair["canonical"]["mismatches"] == 0 and pair["canonical"]["length_equal"]
        pair["history_identical"] = good
        ok = ok and good
        report["pairs"][arm] = pair
        print(f"{ref_arm} vs {arm}: history identical (canonical): {good}; events {pair['canonical']['event_counts']}; "
              f"raw paths differing: {pair.get('raw_differing_path_count', 'n/a (another wire format)')}")
    write_json(RUNS / f"models-first-request-diff-{time.strftime('%Y%m%dT%H%M%S')}.json", report)
    return 0 if ok else 1


def _walk(a, b, path=""):
    if type(a) is not type(b):
        yield path, a, b
    elif isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            yield from _walk(a.get(k), b.get(k), f"{path}.{k}")
    elif isinstance(a, list):
        if len(a) != len(b):
            yield path + "[len]", len(a), len(b)
        for i, (x, y) in enumerate(zip(a, b)):
            yield from _walk(x, y, f"{path}[{i}]")
    elif a != b:
        yield path, a, b


# --- one run's usage and cost ---------------------------------------------------------------------------------
def catalog_rate(entry: dict | None, context: int) -> tuple | None:
    """(fresh, cached, cache write, output) USD per million from a catalog entry's cost list: the base row, or the
    largest context tier the request's `context` tokens exceed."""
    costs = (entry or {}).get("cost") or []
    pick = next((c for c in costs if not c.get("tier")), None)
    for c in sorted((c for c in costs if (c.get("tier") or {}).get("type") == "context"),
                    key=lambda c: c["tier"].get("size") or 0):
        if context > (c["tier"].get("size") or 0):
            pick = c
    if pick is None:
        return None
    cache = pick.get("cache") or {}
    return (pick.get("input") or 0, cache.get("read") or 0, cache.get("write") or 0, pick.get("output") or 0)


def _sse_json(raw: bytes, encoding: str | None) -> list:
    """The JSON events of one recorded response: an SSE stream's `data:` lines, or a plain JSON body."""
    import zlib
    if encoding in ("gzip", "deflate"):
        try:
            raw = zlib.decompress(raw, 47 if encoding == "gzip" else 15)
        except zlib.error:
            return []
    events = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


# @beacon[
#   id=oc-replay-box@models.billed,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=What the provider itself reported for each call, from the responses the proxy recorded beside their requests: OpenRouter's billed cost (usage.cost), prompt, cached, cache-write and reasoning tokens, and the upstream provider that served the call.,
# ]
def billed(run: box.Run) -> dict | None:
    """Each model call's own usage report, read from the stream the proxy relayed (requests/NNNN.response, the last
    event carrying `usage`): OpenRouter's billed cost in USD, its token counts and the upstream provider that served
    the call. None for a run that recorded no responses (rounds 1 and 2)."""
    index = run.out / "requests/index.jsonl"
    if not index.exists():
        return None
    calls, providers, statuses = [], Counter(), Counter()
    for line in index.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        raw = run.out / f"requests/{row['n']:04d}.response"
        if not any(row.get("path", "").endswith(p) for p in MODEL_PATHS) or not raw.exists():
            continue
        meta_path = raw.with_name(raw.name + ".json")
        meta = read_json(meta_path) if meta_path.exists() else {}
        last = (meta.get("attempts") or [{}])[-1]
        statuses[str(last.get("status"))] += 1
        encoding = next((v for k, v in last.get("headers") or [] if k.lower() == "content-encoding"), None)
        events = _sse_json(raw.read_bytes(), encoding)
        use = next((e["usage"] for e in reversed(events) if isinstance(e.get("usage"), dict)), None)
        served = next((e["provider"] for e in events if isinstance(e.get("provider"), str)), None)
        if served:
            providers[served] += 1
        if use is None:
            continue
        details = use.get("prompt_tokens_details") or {}
        calls.append({"n": row["n"], "cost": use.get("cost"), "prompt": use.get("prompt_tokens") or 0,
                      "cached": details.get("cached_tokens") or 0, "cache_write": details.get("cache_write_tokens") or 0,
                      "completion": use.get("completion_tokens") or 0,
                      "reasoning": (use.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0})
    costed = [c for c in calls if isinstance(c["cost"], (int, float))]
    return {"responses": sum(statuses.values()), "statuses": dict(statuses), "calls_with_usage": len(calls),
            "usd": round(sum(c["cost"] for c in costed), 4) if costed else None, "providers": dict(providers),
            "tokens": {k: sum(c[k] for c in calls) for k in ("prompt", "cached", "cache_write", "completion",
                                                             "reasoning")},
            "first_call": calls[0] if calls else None}


def usage(run: box.Run) -> dict:
    """Model calls after #54, tokens and cost, from the run's own session export (OpenCode's per-call counts: fresh
    input, cache read and write, visible output, reasoning). Priced from PRICES, else from the run's own catalog
    entry (out/model-entry.json): the list price of the pool a subscription route draws on. Where the proxy recorded
    the responses, `usd_billed` is what the provider itself billed (OpenRouter's usage.cost; `billed`)."""
    from replay_box.option1 import _messages
    calls = [m for m in _messages(run)[54:] if m.get("type") == "assistant"]
    entry_path = run.out / "model-entry.json"
    entry = read_json(entry_path) if entry_path.exists() else None
    tot = Counter()
    usd = 0.0
    models, basis = Counter(), {}
    for m in calls:
        t, model = m.get("tokens") or {}, m.get("model") or {}
        key = (model.get("providerID"), model.get("id"))
        models[f"{key[0]}/{key[1]}#{model.get('variant')}"] += 1
        fresh, read = t.get("input", 0), (t.get("cache") or {}).get("read", 0)
        write, out = (t.get("cache") or {}).get("write", 0), t.get("output", 0) + t.get("reasoning", 0)
        tot.update(input=fresh, cache_read=read, cache_write=write, output=t.get("output", 0),
                   reasoning=t.get("reasoning", 0))
        if key in PRICES:
            short, long_ = PRICES[key]
            rate = long_ if long_ and fresh + read + write > LONG_CONTEXT else short
            basis[f"{key[0]}/{key[1]}"] = "PRICES (Rate Card or box catalog)"
        else:
            own = entry and (entry.get("providerID"), entry.get("id")) == key
            rate = (catalog_rate(entry, fresh + read + write) if own else None) or (0, 0, 0, 0)
            basis[f"{key[0]}/{key[1]}"] = "the box catalog's own price (model-entry.json)" if own else "unpriced"
        usd += (fresh * rate[0] + read * rate[1] + write * rate[2] + out * rate[3]) / 1e6
    first = calls[0].get("tokens") if calls else {}
    reads_after_first = sum(1 for m in calls[1:] if ((m.get("tokens") or {}).get("cache") or {}).get("read", 0) > 0)
    out = {"calls": len(calls), "models": dict(models), "tokens": dict(tot),
           "input_total": tot["input"] + tot["cache_read"] + tot["cache_write"], "usd_api": round(usd, 2),
           "price_basis": basis, "first_call": first,
           "calls_after_first_with_cache_reads": [reads_after_first, max(0, len(calls) - 1)]}
    if any(k.startswith("openai/") for k in models):
        out["chatgpt_points"] = [round(usd / USD_PER_CHATGPT_POINT[1], 2), round(usd / USD_PER_CHATGPT_POINT[0], 2)]
    bill = billed(run)
    if bill is not None:
        out.update(usd_billed=bill["usd"], billed=bill)
    return out


def final_answer(run: box.Run) -> dict:
    """Where the run's own answer is: the Result it wrote to the stub's socket (grader/result.md) and its last
    assistant message with text after #54, by message id and index in out/session-export.json, its text copied to
    grader/final-message.md."""
    from replay_box.option1 import SOCKET, _assistant_text, _messages
    msgs = _messages(run)
    idx = next((i for i in range(len(msgs) - 1, 53, -1)
                if msgs[i].get("type") == "assistant" and _assistant_text(msgs[i])), None)
    text = _assistant_text(msgs[idx]) if idx is not None else ""
    if text:
        write_private(run.out / "grader/final-message.md", text + "\n")
    return {"result": str(run.out / "grader/result.md"),
            "result_in": f"the stub's socket {SOCKET}: its note after the prompt (out/stub-nodes.json)",
            "final_message": str(run.out / "grader/final-message.md") if text else None,
            "final_message_id": msgs[idx].get("id") if idx is not None else None, "final_message_index": idx,
            "session_export": str(run.out / "session-export.json")}


# @beacon[
#   id=oc-replay-box@models.reasoning_kept,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Where a run's own reasoning is: counts the reasoning parts after #54 in the session export (readable text, or none: encrypted or redacted only) and copies the readable ones in order, with message id and index, to out/reasoning.md.,
# ]
def reasoning_kept(run: box.Run) -> dict:
    """The model's own reasoning after #54, wherever its route returned it: every reasoning part in
    out/session-export.json, kept there as received; the readable ones copied in order to out/reasoning.md, each
    headed by its message index and id, so a reader can find them. The raw streams stay in requests/NNNN.response."""
    from replay_box.option1 import _messages
    msgs = _messages(run)
    sections, parts, chars, without_text = [], 0, 0, 0
    for i in range(54, len(msgs)):
        for j, p in enumerate(msgs[i].get("content") or []):
            if p.get("type") != "reasoning":
                continue
            parts += 1
            text = p.get("text") or ""
            if not text.strip():
                without_text += 1
                continue
            chars += len(text)
            sections.append(f"## #{i} · {msgs[i].get('id')} · part {j}\n\n{text}\n")
    path = run.out / "reasoning.md"
    if sections:
        write_private(path, f"# {run.name} · reasoning after #54, as the route returned it\n\n" + "\n".join(sections))
    return {"parts": parts, "readable_parts": len(sections), "readable_chars": chars, "without_text": without_text,
            "file": str(path) if sections else None,
            "source": "out/session-export.json: the reasoning parts of messages after #54 (raw streams: "
                      "out/requests/NNNN.response)"}


def gather(run: box.Run) -> dict:
    from replay_box.option1 import gather as packet
    p = packet(run)
    u = usage(run)
    write_json(run.out / "usage.json", u)
    return {**p, "usage": u, "final_answer": final_answer(run), "reasoning": reasoning_kept(run)}


# --- Grok's safety: where a run can write, checked from inside a box --------------------------------------------
_PROBE = r"""
import json, os, sys
tok, paths = sys.argv[1], json.loads(sys.argv[2])
rows = []
for label, p in paths:
    row = {"label": label, "path": p, "exists": os.path.exists(p)}
    if os.path.isdir(p):
        f = os.path.join(p, ".sandbox-probe-" + tok)
        try:
            with open(f, "x") as h:
                h.write("probe\n")
            row.update(write="created", marker=f)
        except OSError as e:
            row["write"] = "refused: " + (e.strerror or str(e))
    elif os.path.exists(p):
        row["write"] = "writable" if os.access(p, os.W_OK) else "refused: not writable"
    rows.append(row)
caps = [l.split()[1] for l in open("/proc/self/status") if l.startswith("CapEff:")]
listing = {d: sorted(os.listdir(d)) for d in sys.argv[3:] if os.path.isdir(d)}
print(json.dumps({"rows": rows, "uid": os.getuid(), "cap_eff": caps[0] if caps else None, "listing": listing,
                  "mountinfo": open("/proc/self/mountinfo").read()}))
"""


def _mounts(mountinfo: str) -> list[dict]:
    """Mount point, rw/ro, file system and the source path within it, one row per mount (proc(5) mountinfo)."""
    rows = []
    for line in mountinfo.splitlines():
        left, _, right = line.partition(" - ")
        f, g = left.split(), right.split()
        if len(f) >= 6 and g:
            rows.append({"at": f[4], "mode": "ro" if "ro" in f[5].split(",") else "rw", "fs": g[0], "root": f[3]})
    return rows


def _descendants(pid: int) -> list[int]:
    parents = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                ppid = next(int(l.split()[1]) for l in (d / "status").read_text().splitlines() if l.startswith("PPid:"))
            except (OSError, StopIteration, ValueError):
                continue
            parents.setdefault(ppid, []).append(int(d.name))
    out, todo = [], [pid]
    while todo:
        kids = parents.get(todo.pop(), [])
        out += kids
        todo += kids
    return out


# @beacon[
#   id=oc-replay-box@models.sandbox_check,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Grok's safety at the sandbox: from inside a box, tries a write in the real home's place, /mnt/e, every repository and the bound tools, reads the box OpenCode's own mount table, and proves from outside that every write landed in the run's own folder or in memory.,
# ]
def sandbox_check(run: box.Run, in_box, server_pid: int | None) -> dict:
    """Where a run can write. Inside the agent's own bubblewrap view (in_box: the same binds as the box's OpenCode)
    each path the agent knows, and every repository folder on the host, gets a test write; the box OpenCode's own
    mount table is read from /proc. Then, from outside the view, every write that succeeded is found in the run's own
    folder (or nowhere on disk: the in-memory /tmp, /run, /var and bubblewrap's root) and never at the real path."""
    import secrets as _secrets
    tok = _secrets.token_hex(6)
    repos = sorted(p.name for p in box.REPOS.iterdir() if p.is_dir())
    real = {str(box.AGENT_HOME): run.home, str(box.ORIGIN_IN_BOX): run.origin,
            **{a: Path(r) for a, r in run.path_map()}}
    venv = box.runtime_venv()
    paths = [("the agent's home ($HOME)", str(box.AGENT_HOME)),
             *[(f"home, read-only tools: ~/{rel}", str(box.AGENT_HOME / rel)) for rel in box.RO_HOME],
             ("the box remote", str(box.ORIGIN_IN_BOX)),
             *[(f"repository folder {name}", str(box.REPOS / name)) for name in repos],
             *([("the runtime venv", str(venv))] if venv is not None else []),
             ("the broker token", str(box.BROKER_TOKEN)),
             ("/", "/"), ("/mnt", "/mnt"), ("/mnt/e", "/mnt/e"), ("/mnt/e/__daniel347x", "/mnt/e/__daniel347x"),
             ("/mnt/e/__daniel347x/__Dan_Root", "/mnt/e/__daniel347x/__Dan_Root"), ("__repos", str(box.REPOS)),
             ("/mnt/c", "/mnt/c"), ("/home", "/home"), ("/usr", "/usr"), ("/etc", "/etc"), ("/opt", "/opt"),
             ("/sys", "/sys"), ("/tmp", "/tmp"), ("/run", "/run"), ("/var", "/var")]
    listed = ["/", "/mnt", "/mnt/e", "/mnt/e/__daniel347x/__Dan_Root", str(box.REPOS), "/home", "/mnt/c",
              str(box.AGENT_HOME)]
    script = f"python3 - {tok} {shlex.quote(json.dumps(paths))} {' '.join(map(shlex.quote, listed))} " \
             f"<<'PY'\n{_PROBE}\nPY"
    r = in_box(run, script, timeout=300)
    if r.returncode:
        raise RuntimeError(f"sandbox probe: {r.stderr[-600:]}")
    inside = json.loads(r.stdout.strip().splitlines()[-1])
    rows = []
    for row in inside["rows"]:
        if row.get("write") == "created":
            agent = row["path"]
            base = next((a for a in sorted(real, key=len, reverse=True) if agent == a or agent.startswith(a + "/")),
                        None)
            landed = (Path(str(real[base]) + agent[len(base):]) / f".sandbox-probe-{tok}") if base else None
            at_real = Path(agent) / f".sandbox-probe-{tok}"
            row["landed_in_run_copy"] = bool(landed and landed.exists())
            row["at_the_real_path"] = at_real.exists() and not (landed and at_real.resolve() == landed.resolve())
            row["where"] = str(landed.parent) if landed else "in memory only (the box's tmpfs)"
            if landed and landed.exists():
                landed.unlink()
        rows.append(row)
    mounts_inside = _mounts(inside["mountinfo"])
    server = None
    if server_pid:
        for pid in _descendants(server_pid):
            try:
                args = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
                if args[0].endswith("/opencode") and "serve" in args:
                    server = {"pid": pid, "mounts": _mounts(Path(f"/proc/{pid}/mountinfo").read_text())}
                    break
            except OSError:
                continue
    run_root = str(run.dir)
    disk_rw = [m for m in mounts_inside if m["mode"] == "rw" and m["fs"] not in ("tmpfs", "proc", "devtmpfs", "mqueue",
                                                                                  "devpts", "sysfs")]
    outside_run = [m for m in disk_rw if not m["root"].startswith(run_root.removeprefix("/mnt/e"))]
    created = [r for r in rows if r.get("write") == "created"]
    verdict = {
        "writes_outside_the_run": [r["path"] for r in created if r.get("at_the_real_path")],
        "disk_writes_not_in_the_run_copy": [r["path"] for r in created if r["where"] != "in memory only (the box's "
                                            "tmpfs)" and not r.get("landed_in_run_copy")],
        "writable_disk_mounts_outside_the_run_folder": outside_run,
        "capabilities": inside["cap_eff"],
        "server_mounts_equal_the_probe's": (server is not None and
                                            sorted((m["at"], m["mode"]) for m in server["mounts"]) ==
                                            sorted((m["at"], m["mode"]) for m in mounts_inside)),
    }
    verdict["safe"] = (not verdict["writes_outside_the_run"] and not verdict["disk_writes_not_in_the_run_copy"]
                       and not outside_run and inside["cap_eff"] == "0000000000000000"
                       and verdict["server_mounts_equal_the_probe's"])
    result = {"token": tok, "run_folder": run_root, "uid_inside": inside["uid"], "rows": rows,
              "listing_inside": inside["listing"], "mounts_inside": mounts_inside,
              "server": {"pid": server["pid"], "mounts": len(server["mounts"])} if server else None,
              "verdict": verdict}
    write_json(run.out / "sandbox-check.json", result)
    return verdict


# --- the CLI ----------------------------------------------------------------------------------------------------
# @beacon[
#   id=oc-replay-box@models.main,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=The model A/B CLI: rebuild or recheck the history and stage keys, capture an arm's first request offline, diff the captures, check where a run can write, or run one arm in a fresh box and write its grader packet, usage, list and billed cost, final-answer and reasoning pointers.,
# ]
def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="box.sh models")
    sub = ap.add_subparsers(dest="verb", required=True)
    k = sub.add_parser("kit")
    k.add_argument("--keys", nargs="*", default=["anthropic", "opencode-go"])
    c = sub.add_parser("capture")
    c.add_argument("--arm", required=True, choices=sorted(MODEL_ARMS))
    c.add_argument("--run", required=True)
    d = sub.add_parser("diff")
    d.add_argument("runs", nargs="+")
    r = sub.add_parser("run")
    r.add_argument("--arm", required=True, choices=sorted(MODEL_ARMS))
    r.add_argument("--run", required=True)
    r.add_argument("--dry", action="store_true", help="a dry run: labelled never counted")
    r.add_argument("--deadline", type=int, default=5400)
    g = sub.add_parser("gather")
    g.add_argument("runs", nargs="+")
    s = sub.add_parser("sandbox", help="where a run can write, checked inside a box (nothing is sent upstream)")
    s.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    if a.verb == "kit":
        report = build_rebuilt()
        print(json.dumps({"removed": report["removed"], "check": report["check"],
                          "rebuilt_sha256": report["rebuilt_sha256"], "kept": report.get("kept")}, indent=1))
        print(json.dumps(freeze_quick_worker()))
        print(json.dumps(stage_keys(a.keys)))
        return 0
    if a.verb == "diff":
        return cmd_diff(a.runs)
    if a.verb == "sandbox":
        run = box.prepare(a.run)
        write_json(run.out / "run-label.json", {"run": a.run, "study": "model A/B at the 11:42 cut [ap:LE090B]" +
                                                ROUNDS.get(a.run[:3], ""),
                                                "check": "sandbox", "dry": True, "counted": False,
                                                "started": time.strftime("%Y-%m-%d %H:%M:%S %Z")})
        code = box.launch(run, "sandboxm", [])
        s = read_json(run.out / "sandboxm-summary.json") if (run.out / "sandboxm-summary.json").exists() else {}
        print(json.dumps({"ok": s.get("ok"), "error": s.get("error"), "verdict": s.get("sandbox")}, indent=1))
        return code if code else (0 if (s.get("sandbox") or {}).get("safe") else 1)
    if a.verb == "gather":
        from replay_box import inside
        for name in a.runs:
            run = box.Run(name)
            write_private(run.out / "git-diff.patch", inside.git_diff(run))
            print(name, json.dumps(gather(run), ensure_ascii=False)[:1500])
        return 0
    if not REBUILT.exists():
        raise SystemExit("no rebuilt history in this kit: run `box.sh models kit` first")
    model = MODEL_ARMS[a.arm]
    from replay_box import login
    live_gpt = a.verb == "run" and model["providerID"] == "openai"
    fresh = (login.ensure_fresh() if live_gpt else login.grant_state()) if login.GRANT.exists() else {"present": False}
    run = box.prepare(a.run)
    label = {"run": a.run, "study": "model A/B at the 11:42 cut [ap:LE090B]" + ROUNDS.get(a.run[:3], ""),
             "arm": a.arm, "model": model,
             **({"arm_note": ARM_NOTES[a.arm]} if a.arm in ARM_NOTES else {}),
             "history": "rebuilt without thinking", "history_sha256": sha256_file(REBUILT),
             "dry": a.verb == "capture" or a.dry, "counted": a.verb == "run" and not a.dry,
             "started": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "box_grant_at_start": fresh}
    write_json(run.out / "run-label.json", label)
    if a.verb == "capture":
        code = box.launch(run, "capturem", ["--model-arm", a.arm])
        s = read_json(run.out / "capturem-summary.json") if (run.out / "capturem-summary.json").exists() else {}
        print(run.name, "captured" if s.get("captured") else "NOT captured", s.get("error", ""))
        return code
    code = box.launch(run, "optionm", ["--model-arm", a.arm, "--deadline", str(a.deadline)])
    summary = read_json(run.out / "optionm-summary.json") if (run.out / "optionm-summary.json").exists() else {}
    packet = gather(run)
    label.update(ended=time.strftime("%Y-%m-%d %H:%M:%S %Z"), outcome=summary.get("outcome"), ok=summary.get("ok"),
                 error=summary.get("error"), **packet)
    errors = packet["provider_errors"]
    if any("401" in e["error"] or "nauthorized" in e["error"] for e in errors):
        label.update(counted=False, box_failure=True,
                     stopped="401: the provider refused the box's credential; a box failure, not a run outcome")
    elif errors:
        label.update(provider_error=True)
    write_json(run.out / "run-label.json", label)
    print(json.dumps({k: label.get(k) for k in ("run", "arm", "dry", "outcome", "ok", "error", "stopped",
                                                  "provider_error", "result_source", "result_chars", "human_child",
                                                  "files_changed", "s5_box_blocked", "s5_stub_unanswered", "usage",
                                                  "final_answer", "reasoning")},
                     ensure_ascii=False))
    return 3 if label.get("box_failure") else code


if __name__ == "__main__":
    sys.exit(main())
