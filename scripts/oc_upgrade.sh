#!/usr/bin/env bash
# oc_upgrade.sh — upgrade OpenCode safely with respect to OUR tooling (plugins, config, proxy).
#
#   bash scripts/oc_upgrade.sh --check [VERSION]   # contract check only; changes nothing
#   bash scripts/oc_upgrade.sh [VERSION]           # check → upgrade → restart → smoke test
#   bash scripts/oc_upgrade.sh --rollback          # back to the version before the last upgrade
#
# VERSION defaults to the latest GitHub release (anomalyco/opencode). From Windows:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_upgrade.sh --check"
#
# What it protects. `opencode upgrade` swaps ONLY the binary (~/.opencode/bin/opencode); our config,
# plugins and agent files live in ~/.config/opencode and restart_oc_server.sh re-installs them from this
# repo, so an upgrade cannot overwrite them. The real risk is the CONTRACT our plugins rely on inside
# OpenCode, so before upgrading this script:
#   1. makes a sparse, blob-filtered clone of the target tag (~/diagnostics/opencode-src/opencode-vX-filtered),
#      i.e. the version-matched source the Manager reads ([ap:JCTC02]);
#   2. checks the loci our plugins depend on (✅/❌, any ❌ refuses the upgrade unless --force):
#        · MCP tools: tool.execute.after fires BEFORE truncate.output  (tool-output-stub PATH A: the guard)
#        · truncate.ts still reads tool_output.max_bytes               (config/opencode.json switches it off)
#        · built-ins: tool.ts wrap skips truncation when metadata.truncated is set (PATH B shape)
#        · MCP tool names are "<server>_<tool>"                        (the workflowy_ prefix)
#        · the shell tool id is "bash"; read.ts keeps its own byte cap (guard exemptions)
#        · plugin tool() + client.session / client.config APIs          (context_status)
#   3. shows how much the key files changed since the version we run (when that clone exists);
# then (not --check) refuses if any session is busy, upgrades, restarts through restart_oc_server.sh,
# and smoke-tests: version · health · /mcp workflowy connected · plugin errors in the serve log.
# Every upgrade is appended to ~/.local/state/opencode-upgrade/history.tsv (for --rollback).
#
# Written Manager-Session-059 (2026-09-25). Clone ≠ binary: a passing check is strong evidence, not proof;
# the smoke test and the first real use are the proof.

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="$HOME/.opencode/bin/opencode"
SRC_ROOT="$HOME/diagnostics/opencode-src"
LEGACY_CLONE="$HOME/diagnostics/manager-session-027/opencode-v1.18.30-filtered"
STATE="$HOME/.local/state/opencode-upgrade"
HISTORY="$STATE/history.tsv"
PORT=4096
UPSTREAM="https://github.com/anomalyco/opencode.git"

CHECK_ONLY=0; ROLLBACK=0; FORCE=0; TARGET=""
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    --rollback) ROLLBACK=1 ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    v*|[0-9]*) TARGET="${a#v}" ;;
    *) echo "unknown argument: $a"; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
ok() { printf '  ✅ %s\n' "$*"; }
bad() { printf '  ❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
FAILS=0

current="$("$BIN" --version 2>/dev/null | tr -d '[:space:]')"
[ -n "$current" ] || { say "cannot run $BIN --version"; exit 1; }

busy_check() {
  local st
  st="$(curl -s --max-time 5 "http://127.0.0.1:$PORT/session/status" || true)"
  if [ -n "$st" ] && [ "$st" != "{}" ]; then
    say "⛔ sessions are busy: $st"
    say "   Upgrade/restart only when nothing is running (the boom, or this endpoint returning {})."
    exit 3
  fi
}

restart_and_smoke() {
  local want="$1"
  say ""; say "── restart (restart_oc_server.sh) ──"
  bash "$REPO/scripts/restart_oc_server.sh" || { say "❌ restart script failed — see /tmp/opencode-serve.log"; return 1; }
  say ""; say "── smoke test ──"
  local v h m
  v="$("$BIN" --version 2>/dev/null | tr -d '[:space:]')"
  [ "$v" = "$want" ] && ok "binary is $v" || bad "binary is '$v', wanted $want"
  h="$(curl -s --max-time 30 "http://127.0.0.1:$PORT/global/health" || true)"
  echo "$h" | grep -q "\"$want\"" && ok "server healthy, reports $want" || bad "health: ${h:-no answer}"
  m="$(curl -s --max-time 60 "http://127.0.0.1:$PORT/mcp" || true)"
  echo "$m" | tr -d ' \n' | grep -q '"workflowy":{"status":"connected"' && ok "workflowy MCP connected" || bad "workflowy MCP not connected: ${m:0:300}"
  if grep -iE 'plugin.*(error|fail)|failed to load' /tmp/opencode-serve.log >/dev/null 2>&1; then
    bad "plugin errors in /tmp/opencode-serve.log:"; grep -iE 'plugin.*(error|fail)|failed to load' /tmp/opencode-serve.log | tail -5 | sed 's/^/       /'
  else
    ok "no plugin load errors in /tmp/opencode-serve.log"
  fi
  return 0
}

# ───────────────────────────── rollback ─────────────────────────────
if [ "$ROLLBACK" = 1 ]; then
  [ -s "$HISTORY" ] || { say "no upgrade history at $HISTORY — nothing to roll back to"; exit 1; }
  prev="$(tail -1 "$HISTORY" | cut -f2)"
  say "Rolling back: $current → $prev"
  busy_check
  mkdir -p "$STATE"
  "$BIN" upgrade "$prev" -m curl > "$STATE/upgrade.log" 2>&1 || { tail -20 "$STATE/upgrade.log"; say "❌ opencode upgrade $prev failed"; exit 1; }
  printf '%s\t%s\t%s\trollback\n' "$(date -Is)" "$current" "$prev" >> "$HISTORY"
  restart_and_smoke "$prev"
  [ "$FAILS" = 0 ] && say "✅ rolled back to $prev" || say "⚠️ rolled back, but $FAILS smoke check(s) failed"
  exit $(( FAILS > 0 ))
fi

# ───────────────────────────── target ─────────────────────────────
if [ -z "$TARGET" ]; then
  TARGET="$(curl -s --max-time 20 https://api.github.com/repos/anomalyco/opencode/releases/latest \
    | grep -m1 '"tag_name"' | sed -E 's/.*"v?([^"]+)".*/\1/')"
  [ -n "$TARGET" ] || { say "could not read the latest release from GitHub; pass a VERSION"; exit 1; }
fi
say "OpenCode: running $current · target $TARGET"
if [ "$TARGET" = "$current" ] && [ "$CHECK_ONLY" = 0 ]; then
  say "Already on $current. (Use --check to re-run the contract check.)"; exit 0
fi

# ───────────────────────────── source clone ─────────────────────────────
clone_dir() { # version → dir (legacy 1.18.30 clone honoured)
  if [ "$1" = "1.18.30" ] && [ -d "$LEGACY_CLONE/packages/opencode/src" ]; then echo "$LEGACY_CLONE"; else echo "$SRC_ROOT/opencode-v$1-filtered"; fi
}
ensure_clone() {
  local ver="$1" dir; dir="$(clone_dir "$ver")"
  if [ -d "$dir/packages/opencode/src" ]; then echo "$dir"; return 0; fi
  mkdir -p "$SRC_ROOT"
  say "  cloning v$ver (sparse, blob-filtered) → $dir" >&2
  git clone -q --filter=blob:none --no-checkout --depth 1 --branch "v$ver" "$UPSTREAM" "$dir" >&2 \
    && git -C "$dir" sparse-checkout set packages/opencode/src packages/opencode/test packages/tui/src >&2 \
    && git -C "$dir" checkout -q >&2 \
    || { say "  ❌ clone of v$ver failed" >&2; return 1; }
  echo "$dir"
}
say ""; say "── source clone ──"
NEW="$(ensure_clone "$TARGET")" || exit 1
say "  target source: $NEW"
OLD="$(clone_dir "$current")"; [ -d "$OLD/packages/opencode/src" ] || OLD=""

# ───────────────────────────── contract check ─────────────────────────────
S="$NEW/packages/opencode/src"
say ""; say "── contract check against v$TARGET (our plugins' assumptions) ──"

tl="$(grep -n 'truncate.output(textParts' "$S/session/tools.ts" | head -1 | cut -d: -f1)"
if [ -n "$tl" ]; then
  al="$(awk -v L="$tl" 'NR<L && /"tool.execute.after"/ {n=NR} END{print n}' "$S/session/tools.ts")"
  if [ -n "$al" ] && [ $((tl - al)) -lt 120 ]; then ok "MCP: tool.execute.after (line $al) fires before truncate.output (line $tl) — the guard works"
  else bad "MCP: no tool.execute.after shortly before truncate.output (line $tl) — the guard's PATH A may be bypassed"; fi
else
  bad "MCP: 'truncate.output(textParts' not found in session/tools.ts — MCP result handling changed; read it"
fi

grep -q 'tool_output?.max_bytes' "$S/tool/truncate.ts" 2>/dev/null \
  && ok "truncate.ts reads tool_output.max_bytes (our config keeps OpenCode's truncator off)" \
  || bad "truncate.ts no longer reads tool_output.max_bytes — OpenCode may crop Workflowy results again"

grep -q 'metadata.truncated !== undefined' "$S/tool/tool.ts" 2>/dev/null \
  && ok "built-ins: tool.ts wrap still skips when metadata.truncated is set (PATH B)" \
  || bad "built-ins: tool.ts wrap changed — re-read PATH B's assumptions"

grep -qE 'toolName = .*sanitize\(clientName\) \+ "_" \+ sanitize\(name\)' "$S/mcp/catalog.ts" 2>/dev/null \
  && ok "MCP tool names are <server>_<tool> (workflowy_ prefix holds)" \
  || bad "MCP tool naming changed (mcp/catalog.ts toolName) — the workflowy_ policy may not match"

grep -qE 'ToolID = "bash"' "$S/tool/shell/id.ts" 2>/dev/null \
  && ok "shell tool id is \"bash\" (tail-direction stub)" || bad "shell tool id changed (tool/shell/id.ts)"
grep -qE '^const MAX_BYTES' "$S/tool/read.ts" 2>/dev/null \
  && ok "read.ts keeps its own byte cap (safe to exempt from the guard)" || bad "read.ts byte cap gone — reconsider exempting read"

grep -q '"tool.execute.after"' "$S/session/tools.ts" && ok "hook name \"tool.execute.after\" present" || bad "hook \"tool.execute.after\" not found"
if grep -rqE 'session\.get|session\.messages' "$S/server" 2>/dev/null || grep -rqE '"/session/\{?:?id' "$S/server" 2>/dev/null; then
  ok "session get/messages routes present (context_status)"
else
  say "  ·  could not confirm session routes by grep (context_status) — the smoke test will tell"
fi

# tool-args-display.ts (Manager-Session-115-a): patches a display string into finished tool parts' stored input,
# strips it again before every model request.
grep -q 'input: match.part.state.input' "$S/session/processor.ts" 2>/dev/null \
  && ok "tool-args-display: completion copies input from the STORED part (the patch survives)" \
  || bad "tool-args-display: processor.ts completeToolCall no longer copies the stored input — re-check the plugin"
grep -q '"experimental.chat.messages.transform"' "$S/session/prompt.ts" 2>/dev/null \
  && ok "tool-args-display: experimental.chat.messages.transform still runs before model requests (the strip)" \
  || bad "tool-args-display: messages.transform hook gone from prompt.ts — models would SEE the args key; disable the plugin"
grep -rq 'updatePart' "$S/server/routes/instance/httpapi/groups/session.ts" 2>/dev/null \
  && ok "tool-args-display: PATCH part route (part.update) present" \
  || bad "tool-args-display: part.update route not found — the display patch will fail (harmless, but dead)"
TUI="$NEW/packages/tui/src/routes/session/index.tsx"
if [ -f "$TUI" ]; then
  grep -q 'typeof value === "string" || typeof value === "number" || typeof value === "boolean"' "$TUI" \
    && ok "tool-args-display: the TUI generic row still shows only primitive args (plugin still needed)" \
    || say "  ·  tool-args-display: the TUI's generic-row input() changed — it may show objects natively now; check whether the plugin is still needed"
else
  say "  ·  tool-args-display: TUI source not in the clone (older clone); skipped"
fi

if [ -n "$OLD" ] && [ "$OLD" != "$NEW" ]; then
  say ""; say "── changed since v$current (lines of diff in the files we depend on) ──"
  for f in session/tools.ts session/processor.ts session/prompt.ts tool/truncate.ts tool/tool.ts mcp/catalog.ts tool/read.ts tool/shell.ts config/config.ts plugin/index.ts; do
    if [ -f "$OLD/packages/opencode/src/$f" ] || [ -f "$S/$f" ]; then
      n="$(diff -u "$OLD/packages/opencode/src/$f" "$S/$f" 2>/dev/null | grep -cE '^[+-][^+-]')"
      printf '  %-22s %s\n' "$f" "$([ "$n" = 0 ] && echo unchanged || echo "$n lines changed")"
    fi
  done
fi

say ""
if [ "$FAILS" -gt 0 ]; then
  say "❌ $FAILS contract check(s) failed for v$TARGET."
  if [ "$CHECK_ONLY" = 1 ] || [ "$FORCE" = 0 ]; then
    say "   Not upgrading. Read the failing file(s) in $S, adjust our plugin/config, or re-run with --force."
    exit 4
  fi
  say "   --force given: continuing anyway."
else
  say "✅ contract holds for v$TARGET."
fi
[ "$CHECK_ONLY" = 1 ] && { say "(--check: nothing changed.)"; exit 0; }

# ───────────────────────────── upgrade ─────────────────────────────
busy_check
mkdir -p "$STATE"
say ""; say "── upgrade $current → $TARGET ──"
"$BIN" upgrade "$TARGET" -m curl > "$STATE/upgrade.log" 2>&1 || { tail -20 "$STATE/upgrade.log"; say "❌ opencode upgrade failed; nothing restarted (log: $STATE/upgrade.log)"; exit 1; }
say "  upgraded (installer log: $STATE/upgrade.log)"
mkdir -p "$STATE"
printf '%s\t%s\t%s\tupgrade\n' "$(date -Is)" "$current" "$TARGET" >> "$HISTORY"
FAILS=0
restart_and_smoke "$TARGET"
say ""
if [ "$FAILS" = 0 ]; then
  say "✅ OpenCode $current → $TARGET, restarted, smoke test clean."
else
  say "⚠️ upgraded to $TARGET but $FAILS smoke check(s) failed."
fi
say "   Roll back: bash $REPO/scripts/oc_upgrade.sh --rollback   (→ $current)"
say "   Dan: re-attach your TUI — opencode attach http://127.0.0.1:$PORT"
say "   Manager: update [ap:JCTC02] (clone path/tag) if this version is kept."
exit $(( FAILS > 0 ))
