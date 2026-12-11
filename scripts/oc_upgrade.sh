#!/usr/bin/env bash
# oc_upgrade.sh — upgrade OpenCode safely with respect to OUR tooling (plugins, seats, config, proxy).
#
#   bash scripts/oc_upgrade.sh --check [VERSION]   # contract check only; changes nothing
#   bash scripts/oc_upgrade.sh [VERSION]           # check → upgrade → restart → smoke test
#   bash scripts/oc_upgrade.sh --rollback          # back to the version before the last upgrade (same major only)
#   --force                                        # upgrade even though a contract check failed
#   --binary PATH                                  # install this already-downloaded binary (its --version must be
#                                                  # the target) instead of `opencode upgrade`; with --rollback, the
#                                                  # kept previous binary (upstream deletes old releases)
#
# VERSION defaults to the newest vX.Y.Z tag of the running major version (anomalyco/opencode). From Windows:
#   wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_upgrade.sh --check"
#
# What it protects. `opencode upgrade` swaps only the binary (~/.opencode/bin/opencode); our config, plugins and
# agent files live in ~/.config/opencode and restart_oc_server.sh re-installs them from this repo. The risk is the
# CONTRACT our plugins and seat machinery rely on inside OpenCode, so before upgrading this script:
#   1. makes a blob-filtered, sparse clone of the target tag (~/diagnostics/opencode-src/opencode-vX), the
#      version-matched source the Manager reads ([ap:JCTC02]); the sparse set includes packages/ai/src, because the
#      model-effort chain lives there and a core-only clone is not a usable candidate source;
#   2. checks the loci we depend on (✅/❌; any ❌ refuses the upgrade unless --force):
#        · the guard (tool-output-stub): tool.ts triggers execute.after and returns the hook's result, and
#          tool-output.ts leaves a result alone when metadata.truncated is set
#        · the tool names the guard lists: "shell" (tail stub) and "read" (exempt)
#        · the plugin API our plugins call: tool.hook("execute.after") and tool.transform, session.get and
#          session.context, model.list, mcp.transform
#        · seats: a fork's prompt-cache key is its source's (session/affinity.ts), so top-level bases share it
#        · MCP silence: since 2.2 mcp/oauth.ts sends MCP with Bun's timeout: false itself, through FetchHttpClient.Fetch
#          (captured before plugin setup, so mcp-fetch-timeout's global wrapper no longer sees MCP traffic). Before
#          2.2, oauth.ts was loaded only by dynamic import, so the global fetch it captured was the plugin's wrapper.
#          The live proof is scripts/oc_mcp_silence_test.py 600 (a silent 600 s call must survive)
#        · the ChatGPT plan's prompt cache: the "Sign in with ChatGPT" route still sends model calls to api.openai.com
#          (provider/chatgpt.ts) and sets the `session-id` header, by which OpenAI routes this route's prompt cache,
#          to the session's affinity; the session hook "model.request" still hands plugins the request's headers and
#          base URL (plugin/src/promise/session.ts; the usage tap). The live proof is scripts/oc_cache_check.py (turns
#          after the first, and every fork's first turn, read from the cache)
#        · openai-usage-tap: metadata-only model.request and scoped public-native observation (UP-16);
#          the proxy alone observes Responses bodies; no replaceable HTTP-response dependency remains
#   2b. runs the §9 dependency contract (scripts/oc_upgrade_checks.py) in the SAME contract section: reference-resolved
#      OpenAPI shape checks for session identity/prompt/model/history/active/inbox/fork and token counters, plus named
#      SOURCE assertions for the fork boundary, projector copying, instruction inheritance, affinity request path,
#      plugin hook fields, the ChatGPT route and the whole model-effort chain (core + ai + our proxy fold). SOURCE is
#      not candidate-runtime execution: the labels and the per-check limit lines say what --check cannot prove; live
#      proof stays the smoke test, scripts/oc_cache_check.py and scripts/oc_mcp_silence_test.py. Missing or changed
#      shapes/blocks are review alarms with the existing exit-4/--force policy, never an exact-version gate.
#   3. shows how much the key files changed since the version we run (when that clone exists);
# then (not --check) refuses only a running OpenCode Manager, upgrades (`opencode upgrade VERSION --method curl`), restarts
# through restart_oc_server.sh (whose config check runs on the NEW binary, so a plugin that no longer loads refuses
# the restart and the service keeps running), and smoke-tests the version the binary and the server report.
# Every upgrade is appended to ~/.local/state/opencode-upgrade/history.tsv (for --rollback).
#
# Clone ≠ binary: a passing check is strong evidence, not proof; the smoke test and the first real use are the proof.

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPC_PRELUDE_REFRESH=1
OPC_PRELUDE_SKIP=0
for _ocu_a in "$@"; do
  case "$_ocu_a" in
    --check|-h|--help) OPC_PRELUDE_SKIP=1; break ;;
  esac
done
OPC_PRELUDE_SCRIPT=scripts/oc_upgrade.sh
if [ -f "$REPO/scripts/_published_source_prelude.sh" ]; then
  source "$REPO/scripts/_published_source_prelude.sh"
elif _opc_mode="$(/bin/bash "$REPO/scripts/source_entry.sh" --read-mode 2>/dev/null)"; then
  # A tree copied without scripts/ (a staged lone launcher, a fixture) still rebinds when not published.
  [ "$_opc_mode" = "published" ] || exec /bin/bash "$REPO/scripts/source_entry.sh" "$OPC_PRELUDE_SCRIPT" -- "$@"
fi
BIN="$HOME/.opencode/bin/opencode"
SRC_ROOT="$HOME/diagnostics/opencode-src"
STATE="$HOME/.local/state/opencode-upgrade"
HISTORY="$STATE/history.tsv"
UPSTREAM="https://github.com/anomalyco/opencode.git"
SPARSE="packages/ai/src packages/schema/src packages/core/src packages/plugin/src packages/server/src packages/cli/src packages/protocol packages/tui/src packages/client/src"
# packages/client/src holds the PTY handoff sidecar `opencode service start` reads (WR-03; client/src/pty-handoff.ts).
# What the §9 checks need on disk before they can say anything honest. An existing core/src alone is NOT enough:
# packages/ai/src carries the effort pipeline, and protocol/openapi.json is the schema the contract is checked against.
REQUIRED_SOURCES="packages/ai/src packages/schema/src packages/core/src packages/protocol/openapi.json packages/server/src/process.ts"

CHECK_ONLY=0; ROLLBACK=0; FORCE=0; JSON_RECEIPT=0; TARGET=""; LOCAL_BIN=""; WANT_BIN=0
RECEIPT_FILE="${OC_RECEIPT_FILE:-}"; WANT_RECEIPT=0
for a in "$@"; do
  if [ "$WANT_BIN" = 1 ]; then LOCAL_BIN="$a"; WANT_BIN=0; continue; fi
  if [ "$WANT_RECEIPT" = 1 ]; then RECEIPT_FILE="$a"; WANT_RECEIPT=0; continue; fi
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    --rollback) ROLLBACK=1 ;;
    --force) FORCE=1 ;;
    --json) JSON_RECEIPT=1 ;;
    --binary) WANT_BIN=1 ;;
    --binary=*) LOCAL_BIN="${a#--binary=}" ;;
    --receipt-file) WANT_RECEIPT=1 ;;
    --receipt-file=*) RECEIPT_FILE="${a#--receipt-file=}" ;;
    -h|--help) sed -n '2,/^$/p' "$0"; exit 0 ;;
    v*|[0-9]*) TARGET="${a#v}" ;;
    *) echo "unknown argument: $a" >&2
       if [ "$JSON_RECEIPT" = 1 ]; then
         _ocu_error_args=(--outcome failed --error-message "unknown argument: $a")
         [ -n "$RECEIPT_FILE" ] && _ocu_error_args+=(--receipt-file "$RECEIPT_FILE")
         python3 "$REPO/scripts/oc_receipt.py" emit "${_ocu_error_args[@]}"
       fi
       exit 2 ;;
  esac
done

emit_receipt() {
  [ "$JSON_RECEIPT" = 1 ] || return 0
  local outcome="$1" fails="${2:-}" errmsg="${3:-}"
  local args=(--outcome "$outcome")
  [ -n "$fails" ] && args+=(--checks-failed "$fails")
  [ -n "$errmsg" ] && args+=(--error-message "$errmsg")
  [ -n "$RECEIPT_FILE" ] && args+=(--receipt-file "$RECEIPT_FILE")
  python3 "$REPO/scripts/oc_receipt.py" emit "${args[@]}"
}

[ "$WANT_BIN" = 1 ] && { echo "--binary needs a path" >&2; emit_receipt failed "" "--binary needs a path"; exit 2; }
[ "$WANT_RECEIPT" = 1 ] && { echo "--receipt-file needs a path" >&2; emit_receipt failed "" "--receipt-file needs a path"; exit 2; }

say() { printf '%s\n' "$*"; }
ok() { printf '  ✅ %s\n' "$*"; }
bad() { printf '  ❌ %s\n' "$*"; FAILS=$((FAILS+1)); }
note() { printf '  ⚠️  %s\n' "$*"; }
FAILS=0

current="$("$BIN" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+[^[:space:]]*' | head -1)"   # prints "opencode vX.Y.Z"
[ -n "$current" ] || { say "cannot run $BIN --version"; emit_receipt failed "" "cannot run $BIN --version"; exit 1; }
major="${current%%.*}"

busy_check() {
  python3 "$REPO/scripts/opencode_server.py" --check-managers || { emit_receipt failed "" "running OpenCode Manager blocked upgrade"; exit 3; }
}

# Put version $1 at $BIN: OpenCode's own installer, or (--binary) the given file once it reports that version,
# copied beside $BIN and renamed over it, so the running service keeps its old inode until the restart.
install_binary() {
  local want="$1" got
  if [ -z "$LOCAL_BIN" ]; then
    "$BIN" upgrade "$want" --method curl > "$STATE/upgrade.log" 2>&1
    return
  fi
  got="$("$LOCAL_BIN" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+[^[:space:]]*' | head -1)"
  [ "$got" = "$want" ] || { echo "--binary $LOCAL_BIN reports '${got:-nothing}', not $want" > "$STATE/upgrade.log"; return 1; }
  cp "$LOCAL_BIN" "$BIN.new.$$" && chmod 755 "$BIN.new.$$" && mv -f "$BIN.new.$$" "$BIN" \
    && echo "installed $LOCAL_BIN ($got) at $BIN" > "$STATE/upgrade.log"
}

restart_and_smoke() {
  local want="$1" v info
  say ""; say "── restart (restart_oc_server.sh: config check on the new binary, install, service restart, MCP) ──"
  bash "$REPO/scripts/restart_oc_server.sh" --warm || { bad "warm restart refused or failed (output above); inspect its reported effects"; return 1; }
  say ""; say "── smoke test ──"
  v="$("$BIN" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+[^[:space:]]*' | head -1)"
  [ "$v" = "$want" ] && ok "binary is $v" || bad "binary is '$v', wanted $want"
  # `opencode api` can start a missing service. Keep that host outside the tools slice and strip the caller's identity.
  info="$(python3 "$REPO/scripts/memory_cap_host.py" python3 "$REPO/scripts/service_env.py" --service opencode \
    "$BIN" api get /api/info 2>/dev/null | tr -d '[:space:]' || true)"
  echo "$info" | grep -q "\"version\":\"$want\"" && ok "the service reports $want" || bad "/api/info: ${info:-no answer}"
  return 0
}

# ───────────────────────────── rollback ─────────────────────────────
if [ "$ROLLBACK" = 1 ]; then
  [ -s "$HISTORY" ] || { say "no upgrade history at $HISTORY — nothing to roll back to"; emit_receipt failed "" "no upgrade history at $HISTORY"; exit 1; }
  prev="$(awk -F'\t' -v m="$major" '$4=="upgrade" && $3 ~ "^"m"\\." && $2 ~ "^"m"\\." {p=$2} END{print p}' "$HISTORY")"
  [ -n "$prev" ] || { say "no earlier $major.x version in $HISTORY — a rollback never crosses a major version"; emit_receipt failed "" "no earlier $major.x version in $HISTORY"; exit 1; }
  say "Rolling back: $current → $prev"
  busy_check
  mkdir -p "$STATE"
  install_binary "$prev" || { tail -20 "$STATE/upgrade.log"; say "❌ installing $prev failed"; emit_receipt failed "" "installing $prev failed"; exit 1; }
  printf '%s\t%s\t%s\trollback\n' "$(date -Is)" "$current" "$prev" >> "$HISTORY"
  restart_and_smoke "$prev"
  if [ "$FAILS" = 0 ]; then
    say "✅ rolled back to $prev"
    emit_receipt ok 0 ""
  else
    say "⚠️ rolled back, but $FAILS smoke check(s) failed"
    emit_receipt failed "$FAILS" "$FAILS smoke check(s) failed"
  fi
  exit $(( FAILS > 0 ))
fi

# ───────────────────────────── target ─────────────────────────────
if [ -z "$TARGET" ]; then   # this major's versions are git tags (vX.Y.Z); the GitHub releases list may hold another line
  TARGET="$(git ls-remote --tags "$UPSTREAM" "v$major.*" 2>/dev/null | awk '{print $2}' | sed 's#refs/tags/v##; s#\^{}##' \
    | grep -E '^[0-9]+\.[0-9]+\.[0-9]+$' | sort -uV | tail -1)"
  [ -n "$TARGET" ] || { say "could not read the newest $major.x tag from $UPSTREAM; pass a VERSION"; emit_receipt failed "" "could not read the newest $major.x tag from $UPSTREAM"; exit 1; }
fi
say "OpenCode: running $current · target $TARGET"
if [ "$TARGET" = "$current" ] && [ "$CHECK_ONLY" = 0 ]; then
  say "Already on $current. (Use --check to re-run the contract check.)"
  emit_receipt ok "" ""
  exit 0
fi

# ───────────────────────────── source clone ─────────────────────────────
missing_sources() {
  local dir="$1" f missing=""
  for f in $REQUIRED_SOURCES; do
    [ -e "$dir/$f" ] || missing="$missing $f"
  done
  printf '%s' "${missing# }"
}

source_ready() {
  [ -n "$1" ] && [ -z "$(missing_sources "$1")" ]
}

ensure_clone() {
  local ver="$1" dir="$SRC_ROOT/opencode-v$1"
  if source_ready "$dir"; then echo "$dir"; return 0; fi
  if [ -d "$dir/.git" ]; then
    say "  completing existing clone $dir (missing: $(missing_sources "$dir"))" >&2
    if git -C "$dir" sparse-checkout add $SPARSE >/dev/null 2>&1 \
       || git -C "$dir" sparse-checkout set $SPARSE >/dev/null 2>&1; then
      if source_ready "$dir"; then echo "$dir"; return 0; fi
    fi
    say "  ❌ clone of v$ver is still missing $(missing_sources "$dir") — the candidate source is incomplete; not checking a partial tree" >&2
    return 1
  fi
  mkdir -p "$SRC_ROOT"
  say "  cloning v$ver (sparse: ai/core/plugin/server/cli/protocol/tui/client, blob-filtered) → $dir" >&2
  git clone -q --filter=blob:none --no-checkout --depth 1 --branch "v$ver" "$UPSTREAM" "$dir" >&2 \
    && git -C "$dir" sparse-checkout set $SPARSE >&2 \
    && git -C "$dir" checkout -q >&2 \
    || { say "  ❌ clone of v$ver failed" >&2; return 1; }
  if ! source_ready "$dir"; then
    say "  ❌ clone of v$ver is missing $(missing_sources "$dir") — the candidate source is incomplete" >&2
    return 1
  fi
  echo "$dir"
}
say ""; say "── source clone ──"
NEW="$(ensure_clone "$TARGET")" || { emit_receipt failed "" "source clone failed for v$TARGET"; exit 1; }
say "  target source: $NEW"
OLD="$SRC_ROOT/opencode-v$current"; [ -d "$OLD/packages/core/src" ] || OLD=""

# ───────────────────────────── contract check ─────────────────────────────
P="$NEW/packages"
say ""; say "── contract check against v$TARGET (what our plugins and seats rely on) ──"

grep -q 'hooks.trigger("tool", "execute.after"' "$P/core/src/tool.ts" 2>/dev/null \
  && grep -q 'afterEvent.result.output' "$P/core/src/tool.ts" 2>/dev/null \
  && ok "guard: tool.ts triggers execute.after and returns the hook's result" \
  || bad "guard: tool.ts no longer returns what execute.after leaves in the result — re-read core/src/tool.ts"
grep -q 'metadata?.truncated !== undefined' "$P/core/src/tool-output.ts" 2>/dev/null \
  && ok "guard: tool-output.ts leaves a result alone when metadata.truncated is set (the stub survives)" \
  || bad "guard: tool-output.ts no longer skips metadata.truncated results — OpenCode may truncate the guard's output again"
grep -q 'export const name = "shell"' "$P/core/src/tool/plugin/shell.ts" 2>/dev/null \
  && ok 'tool "shell" (the guard tail-stubs it)' || bad 'the shell tool is no longer named "shell" — update TAIL_TOOLS in plugins/tool-output-stub.ts'
grep -q 'export const name = "read"' "$P/core/src/tool/plugin/read.ts" 2>/dev/null \
  && ok 'tool "read" (the guard exempts it)' || bad 'the read tool is no longer named "read" — update EXEMPT_TOOLS in plugins/tool-output-stub.ts'

grep -q '"execute.after"' "$P/plugin/src/promise/tool.ts" 2>/dev/null && grep -q 'readonly transform' "$P/plugin/src/promise/tool.ts" 2>/dev/null \
  && ok "plugin API: tool.hook(\"execute.after\") and tool.transform" || bad "plugin API: the tool domain changed (plugin/src/promise/tool.ts)"
grep -q '"context"' "$P/plugin/src/promise/session.ts" 2>/dev/null && grep -q '"get"' "$P/plugin/src/promise/session.ts" 2>/dev/null \
  && ok "plugin API: session.get and session.context (context_status)" || bad "plugin API: session.get/context changed (plugin/src/promise/session.ts) — context_status"
grep -q 'list(providerID' "$P/plugin/src/promise/model.ts" 2>/dev/null \
  && ok "plugin API: model.list (context_status's window)" || bad "plugin API: model.list changed (plugin/src/promise/model.ts) — context_status"
grep -q 'readonly transform' "$P/plugin/src/promise/mcp.ts" 2>/dev/null \
  && ok "plugin API: mcp.transform (mcp-fetch-timeout's server list)" || bad "plugin API: mcp.transform changed (plugin/src/promise/mcp.ts)"

grep -q 'session.parentID ?? session.fork?.sessionID ?? session.id' "$P/core/src/session/affinity.ts" 2>/dev/null \
  && ok "seats and the ChatGPT plan's session-id: a fork's prompt-cache key is its source's, a subagent's its parent's" \
  || bad "seats: session/affinity.ts changed — re-check that forks still share their base's prompt-cache key"

if grep -qF 'fetch(url, { ...init, timeout: false }' "$P/core/src/mcp/oauth.ts" 2>/dev/null; then
  # 2.2+: MCP fetches through FetchHttpClient.Fetch, captured before plugin setup (proved live 11-08).
  ok "MCP: OpenCode sends MCP requests with timeout: false itself (mcp/oauth.ts); mcp-fetch-timeout's fetch wrapper does not see them"
elif grep -q 'import("./oauth.js")' "$P/core/src/mcp/client.ts" 2>/dev/null \
   && ! grep -rqE '^import .*from "(\./|\.\./mcp/)oauth(\.js)?"' "$P/core/src" 2>/dev/null; then
  ok "mcp-fetch-timeout: mcp/oauth.ts is loaded only by dynamic import, after plugin setup (the wrapper reaches MCP)"
else
  bad "mcp-fetch-timeout: mcp/oauth.ts may now load before plugins (static import, or client.ts changed): MCP calls"
  note "  silent > ~6 min may lose their reply again. Run scripts/oc_mcp_silence_test.py 600 against the new binary"
fi

CHATGPT="$P/core/src/plugin/provider/chatgpt.ts"
SESSION_API="$P/plugin/src/promise/session.ts"
if grep -qF '"chatgpt-token-sharing"' "$CHATGPT" 2>/dev/null \
   && grep -qF 'const resource = "https://api.openai.com/v1"' "$CHATGPT" 2>/dev/null \
   && grep -qF 'baseURL: resource' "$CHATGPT" 2>/dev/null; then
  ok 'ChatGPT plan: "Sign in with ChatGPT" still sends model calls to api.openai.com'
else
  bad 'ChatGPT plan: the "Sign in with ChatGPT" route changed (core/src/plugin/provider/chatgpt.ts): check its base URL'
  note "  against the proxy's openai route (proxy/oc_payload_proxy.py ROUTES) and config/opencode.json's openai baseURL."
fi
if grep -qF '"model.request": SessionModelRequest' "$SESSION_API" 2>/dev/null \
   && grep -qF 'headers: Record<string, string>' "$SESSION_API" 2>/dev/null \
   && grep -qF 'baseURL?: string' "$SESSION_API" 2>/dev/null; then
  ok 'plugin API: session.hook("model.request") with the request headers and base URL (openai-usage-tap)'
else
  bad 'plugin API: the "model.request" session hook changed (plugin/src/promise/session.ts): openai-usage-tap'
  note "  may no longer stamp the proxy's observation headers."
fi
grep -qF 'evt.headers["session-id"]' "$CHATGPT" 2>/dev/null \
  && ok "ChatGPT plan: OpenCode sets the session-id header the plan's prompt cache keys on (provider/chatgpt.ts)" \
  || bad "ChatGPT plan: provider/chatgpt.ts no longer sets session-id: the plan's prompt cache may hit only by luck (scripts/oc_cache_check.py)"
note 'openai-usage-tap: metadata-only hook/public native observation dependencies are checked by UP-10/UP-16 (no HTTP body hook)'

say ""; say "── dependency contract (§9): reference-resolved schema + SOURCE checks (not candidate execution) ──"
CHECKER="$REPO/scripts/oc_upgrade_checks.py"
if [ ! -f "$CHECKER" ]; then
  bad "dependency contract: $CHECKER is missing — the §9 checks cannot run"
elif ! command -v python3 >/dev/null 2>&1; then
  bad "dependency contract: python3 not found — the §9 checks cannot run"
else
  CHECK_OUT="$(python3 "$CHECKER" --packages "$P" --repo "$REPO" --version "$TARGET" 2>&1)"; CHECK_RC=$?
  printf '%s\n' "$CHECK_OUT" | grep -v '^__oc_upgrade_fails__=' || true
  CHECK_FAILS="$(printf '%s\n' "$CHECK_OUT" | sed -n 's/^__oc_upgrade_fails__=//p' | tail -1)"
  if [ "$CHECK_RC" -ne 0 ] || [ -z "$CHECK_FAILS" ]; then
    bad "dependency contract: the check helper did not complete (exit $CHECK_RC) — run python3 scripts/oc_upgrade_checks.py --packages \"$P\""
  else
    FAILS=$((FAILS + CHECK_FAILS))
  fi
fi

if [ -n "$OLD" ] && [ "$OLD" != "$NEW" ]; then
  say ""; say "── changed since v$current (lines of diff in the files we depend on, §9 loci included) ──"
  for f in core/src/tool.ts core/src/tool-output.ts core/src/tool/plugin/shell.ts core/src/tool/plugin/read.ts \
           core/src/tool/plugin/subagent.ts core/src/session/affinity.ts core/src/model.ts core/src/mcp/client.ts \
           core/src/mcp/oauth.ts core/src/plugin/provider/openai.ts core/src/plugin/provider/chatgpt.ts \
           plugin/src/promise/tool.ts plugin/src/promise/session.ts plugin/src/promise/mcp.ts \
           protocol/openapi.json protocol/src/groups/session.ts core/src/session.ts core/src/session/projector.ts \
            core/src/session/instruction-state.ts core/src/session/model-request.ts \
            core/src/session/execution/restart.ts server/src/process.ts \
           core/src/session/runner/to-llm-message.ts ai/src/route/client.ts ai/src/effort-updates.ts \
            ai/src/protocols/openai-responses.ts ai/src/protocols/open-responses.ts \
            schema/src/session-event.ts schema/src/session-message.ts schema/src/event.ts schema/src/event-manifest.ts \
            core/src/session/runner/step.ts core/src/session/runner/publish-llm-event.ts \
            core/src/session/runner/publish-stream-event.ts \
            core/src/session/message-updater.ts core/src/session/execution.ts core/src/bus.ts core/src/plugin/host.ts \
            plugin/src/promise/event.ts plugin/src/promise/plugin.ts plugin/src/promise/adapter.ts \
            ai/src/route/transport/http.ts ai/src/protocols/openai-freeform.ts core/src/mcp/connection.ts \
            core/src/job.ts core/src/job/list.ts core/src/shell/result.ts core/src/session/sql.ts \
            protocol/src/groups/job.ts protocol/src/groups/persistent-pty.ts schema/src/persistent-pty.ts \
            client/src/pty-handoff.ts client/src/effect/service.ts cli/src/server-process.ts core/src/shell.ts \
            core/src/persistent-pty/index.ts; do
    if [ -f "$OLD/packages/$f" ] && [ -f "$P/$f" ]; then
      n="$(diff -u "$OLD/packages/$f" "$P/$f" 2>/dev/null | grep -cE '^[+-][^+-]')"
      printf '  %-44s %s\n' "$f" "$([ "$n" = 0 ] && echo unchanged || echo "$n lines changed")"
    elif [ -f "$P/$f" ]; then
      printf '  %-44s %s\n' "$f" "not in v$current (new locus)"
    elif [ -f "$OLD/packages/$f" ]; then
      printf '  %-44s %s\n' "$f" "removed in v$TARGET (relocated-locus review)"
    fi
  done
fi

say ""
if [ "$FAILS" -gt 0 ]; then
  say "❌ $FAILS contract check(s) failed for v$TARGET."
  if [ "$CHECK_ONLY" = 1 ] || [ "$FORCE" = 0 ]; then
    say "   Not upgrading. Read the failing file(s) in $P, adjust our plugin/config, or re-run with --force."
    emit_receipt failed "$FAILS" "$FAILS contract check(s) failed for v$TARGET"
    exit 4
  fi
  say "   --force given: continuing anyway."
else
  say "✅ contract holds for v$TARGET."
fi
[ "$CHECK_ONLY" = 1 ] && { say "(--check: nothing changed.)"; emit_receipt ok 0 ""; exit 0; }

# ───────────────────────────── upgrade ─────────────────────────────
busy_check
mkdir -p "$STATE"
say ""; say "── upgrade $current → $TARGET ──"
install_binary "$TARGET" || { tail -20 "$STATE/upgrade.log"; say "❌ installing $TARGET failed; nothing restarted (log: $STATE/upgrade.log)"; emit_receipt failed "" "installing $TARGET failed"; exit 1; }
say "  upgraded (installer log: $STATE/upgrade.log)"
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
say "   Manager: update [ap:JCTC02] (the source clone, now $NEW) if this version is kept."
if [ "$FAILS" = 0 ]; then
  emit_receipt ok 0 ""
else
  emit_receipt failed "$FAILS" "$FAILS smoke check(s) failed"
fi
exit $(( FAILS > 0 ))
