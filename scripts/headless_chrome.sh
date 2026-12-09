#!/usr/bin/env bash
# headless_chrome.sh — run ONE headless Chrome/Chromium invocation without leaving a byte in the account's home.
#
#   bash scripts/headless_chrome.sh [--full-chrome] [--print-browser] ‹chrome flags and URL›
#
# Every run owns a private $P="$(mktemp -d /tmp/oc-chrome-XXXXXX)" tree: XDG_CONFIG_HOME, XDG_CACHE_HOME,
# XDG_DATA_HOME and XDG_STATE_HOME all point inside it, and --user-data-dir="$P/profile" keeps every profile,
# SQLite database and hot journal there. A killed browser (a crash, a test that SIGKILLs it, the timeout below)
# therefore can never drop a profile under ~/.config/google-chrome-for-testing-headless/ again: this wrapper
# survives its child, so its trap — 'rm -rf "$P"' on EXIT, INT and TERM — still runs, after killing this run's
# own process tree.
#
# The binary: a --screenshot or a --dump-dom run uses Playwright's chrome-headless-shell (chromium_headless_shell-*),
# which never needs a full browser; anything else, or --full-chrome, uses Playwright's full chrome (chromium-*) and
# gets --headless=new when the caller passed no --headless flag of its own. Missing, it falls back to whatever
# Chrome/Chromium this machine has. Overrides:
#   OC_CHROME_BIN               an exact browser binary, used for either kind
#   OC_CHROME_HEADLESS_SHELL    the chrome-headless-shell binary
#   OC_CHROME_FULL_CHROME       the full chrome binary
#   OC_CHROME_PLAYWRIGHT_ROOTS  colon-separated Playwright browser roots, then $HOME, then the account's own home
#   OC_CHROME_TIMEOUT           seconds before the run is killed (default 30; timeout --kill-after=5)
#   OC_CHROME_TMPROOT           parent of the private tree (default /tmp; a test gives it its own root)
#
# A caller's own --user-data-dir is honoured (the last one wins, as in Chrome) and stays the caller's to clean;
# only $P, still holding the XDG homes, is always removed. Exit status is the browser's own (124 =
# OC_CHROME_TIMEOUT expired, 137 = it had to be SIGKILLed, 130/143 = this wrapper was interrupted).
set -euo pipefail

die() { printf 'headless_chrome.sh: %s\n' "$*" >&2; exit 2; }

newest_matching() {  # newest_matching ‹glob› — newest by version suffix, nothing when the glob matches nothing
  # shellcheck disable=SC2086
  ls -d $1 2>/dev/null | sort -V -r | head -n 1 || true
}

playwright_roots() {
  local root account_home roots=()
  if [ -n "${OC_CHROME_PLAYWRIGHT_ROOTS:-}" ]; then
    printf '%s\n' "${OC_CHROME_PLAYWRIGHT_ROOTS//:/$'\n'}"
    return 0
  fi
  [ -z "${PLAYWRIGHT_BROWSERS_PATH:-}" ] || roots+=("$PLAYWRIGHT_BROWSERS_PATH")
  [ -z "${HOME:-}" ] || roots+=("$HOME/.cache/ms-playwright")
  account_home="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6 || true)"
  [ -z "$account_home" ] || roots+=("$account_home/.cache/ms-playwright")
  for root in "${roots[@]}"; do printf '%s\n' "$root"; done
}

find_headless_shell() {
  local root candidate
  if [ -n "${OC_CHROME_HEADLESS_SHELL:-}" ]; then printf '%s\n' "$OC_CHROME_HEADLESS_SHELL"; return 0; fi
  [ -z "${OC_CHROME_BIN:-}" ] || { printf '%s\n' "$OC_CHROME_BIN"; return 0; }
  while IFS= read -r root; do
    [ -n "$root" ] || continue
    candidate="$(newest_matching "$root/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")"
    [ -z "$candidate" ] || { printf '%s\n' "$candidate"; return 0; }
  done < <(playwright_roots)
  if command -v chrome-headless-shell >/dev/null 2>&1; then command -v chrome-headless-shell; return 0; fi
  return 1
}

find_full_chrome() {
  local root candidate path
  if [ -n "${OC_CHROME_FULL_CHROME:-}" ]; then printf '%s\n' "$OC_CHROME_FULL_CHROME"; return 0; fi
  [ -z "${OC_CHROME_BIN:-}" ] || { printf '%s\n' "$OC_CHROME_BIN"; return 0; }
  while IFS= read -r root; do
    [ -n "$root" ] || continue
    candidate="$(newest_matching "$root/chromium-*/chrome-linux64/chrome")"
    [ -z "$candidate" ] || { printf '%s\n' "$candidate"; return 0; }
  done < <(playwright_roots)
  for path in google-chrome google-chrome-stable chromium chromium-browser chrome; do
    if command -v "$path" >/dev/null 2>&1; then command -v "$path"; return 0; fi
  done
  return 1
}

# --full-chrome is this script's own switch, never Chrome's; so is --print-browser, which only reports the choice.
want_full=0
headless_flag=0
print_browser=0
args=()
for arg in "$@"; do
  case "$arg" in
    --full-chrome) want_full=1 ;;
    --print-browser) print_browser=1 ;;
    --headless|--headless=*|--headless-shell) headless_flag=1; args+=("$arg") ;;
    *) args+=("$arg") ;;
  esac
done

wants_headless_shell=0
if [ "$want_full" -eq 0 ]; then
  for arg in "${args[@]}"; do
    case "$arg" in
      --screenshot|--screenshot=*|--dump-dom) wants_headless_shell=1 ;;
    esac
  done
fi

browser=""
if [ "$wants_headless_shell" -eq 1 ]; then
  browser="$(find_headless_shell || true)"
  [ -n "$browser" ] || browser="$(find_full_chrome || true)"
else
  browser="$(find_full_chrome || true)"
  [ -n "$browser" ] || browser="$(find_headless_shell || true)"
fi
[ -n "$browser" ] || die "no headless Chrome found: install Playwright's Chromium (npx playwright install chromium), or set OC_CHROME_BIN"
[ -x "$browser" ] || die "not executable: $browser (set OC_CHROME_BIN, or OC_CHROME_HEADLESS_SHELL / OC_CHROME_FULL_CHROME)"
if [ "$print_browser" -eq 1 ]; then printf 'browser=%s\n' "$browser"; exit 0; fi

# One delete target for this whole run, and the profile path that names exactly this run's browser processes.
P="$(mktemp -d "${OC_CHROME_TMPROOT:-/tmp}/oc-chrome-XXXXXX")"
mkdir -p -- "$P/config" "$P/cache" "$P/data" "$P/state" "$P/profile"
export XDG_CONFIG_HOME="$P/config" XDG_CACHE_HOME="$P/cache" XDG_DATA_HOME="$P/data" XDG_STATE_HOME="$P/state"
profile="$P/profile"
own_profile=1
for arg in "${args[@]}"; do
  case "$arg" in
    --user-data-dir=*) profile="${arg#--user-data-dir=}"; own_profile=0 ;;
  esac
done

child=""
chrome_processes() {
  # Every process of this run: the browser, its helpers (crashpad handlers and zygotes carry the profile path in
  # their arguments without --user-data-dir), and anything orphaned by a SIGKILLed browser. Each one names a path no
  # other run can carry — this run's own mktemp tree, plus a caller-supplied profile outside that tree — so nothing
  # else is ever matched.
  local pid rest marker markers=("$P/" "$P")
  [ "$own_profile" -eq 1 ] || markers+=("$profile")
  while read -r pid rest; do
    case "$pid" in ''|*[!0-9]*) continue ;; esac
    [ "$pid" = "$$" ] && continue
    case "$rest" in
      *chrome*)
        for marker in "${markers[@]}"; do
          [ -n "$marker" ] || continue
          case "$rest" in *"$marker"*) printf '%s\n' "$pid"; break ;; esac
        done
        ;;
    esac
  done < <(ps -ww -eo pid=,args= 2>/dev/null || true)
}

stop_chrome_children() {
  # Kill the whole tree and wait for it to be really gone: a dying helper that recreates a profile file after the
  # delete would otherwise put the tree back, which is exactly how a SIGKILLed browser left one behind before.
  local round=() pid
  [ -n "$child" ] && { kill -KILL "$child" 2>/dev/null || true; }
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30; do
    round=()
    while IFS= read -r pid; do [ -z "$pid" ] || round+=("$pid"); done < <(chrome_processes)
    [ "${#round[@]}" -eq 0 ] && return 0
    for pid in "${round[@]}"; do kill -KILL "$pid" 2>/dev/null || true; done
    sleep 0.1
  done
}

cleanup() {
  status="$1"
  trap - EXIT INT TERM
  stop_chrome_children
  if [ -e "$P" ]; then
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      rm -rf -- "$P" 2>/dev/null || true
      [ -e "$P" ] || break
      sleep 0.1
      stop_chrome_children
    done
    rm -rf -- "$P" 2>/dev/null || true
    [ -e "$P" ] && printf 'headless_chrome.sh: could not remove %s\n' "$P" >&2
  fi
  exit "$status"
}
trap 'cleanup "$?"' EXIT
trap 'cleanup 130' INT
trap 'cleanup 143' TERM

status=0
if [ "$wants_headless_shell" -eq 0 ] && [ "$headless_flag" -eq 0 ] && [ "${browser##*/}" != "chrome-headless-shell" ]; then
  timeout --kill-after=5 "${OC_CHROME_TIMEOUT:-30}" "$browser" --headless=new \
    --user-data-dir="$profile" "${args[@]}" &
else
  timeout --kill-after=5 "${OC_CHROME_TIMEOUT:-30}" "$browser" \
    --user-data-dir="$profile" "${args[@]}" &
fi
child=$!
wait "$child" || status=$?
exit "$status"
