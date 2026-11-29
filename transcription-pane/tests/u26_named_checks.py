"""Select named results from the existing Node and headless browser runners."""
import argparse
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from browser_scratch import scratch_root

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent.parent


def tap_checks(text):
    """Read every TAP verdict, including parent and nested named checks."""
    found = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)(not ok|ok)\s+\d+\s+-\s+(.*)$", line)
        if not match:
            continue
        name = match[3]
        directive = re.search(r"\s+#\s*(SKIP|TODO)\b", name, re.I)
        stopped = bool(directive)
        if directive:
            name = name[:directive.start()]
        row = {
            "name": name, "passed": match[2] == "ok" and not stopped,
            **({"failureKind": "unexecuted"} if stopped else {}),
        }
        if not row["passed"]:
            diagnostic = []
            for detail in lines[index + 1:]:
                if detail.strip() == "...":
                    break
                if detail and not detail[0].isspace():
                    break
                diagnostic.append(detail)
            if "interface absent" in "\n".join(diagnostic):
                row["failureKind"] = "interface absent"
        found.append(row)
    if not found or not re.search(r"^1\.\.\d+\s*$", text, re.M):
        raise ValueError("The Node runner did not produce a complete TAP result.")
    return found


def browser_checks(receipt, suite):
    file = receipt / (suite + ".json")
    dom_file = receipt / (suite + ".dom")
    dom = dom_file.read_text(errors="replace") if dom_file.exists() else ""
    if file.exists():
        data = json.loads(file.read_text())
    else:
        match = re.search(r'<pre id="results">(.*?)</pre>', dom, re.S)
        if not match:
            raise ValueError(suite + ": the browser runner has no named result receipt.")
        data = json.loads(html.unescape(match[1]))
    if isinstance(data, dict) and data.get("running"):
        raise ValueError(suite + ": the fixture result is unfinished.")
    if not re.search(r'<body\b[^>]*\bdata-test-passed="(?:true|false)"', dom):
        raise ValueError(suite + ": the fixture has no terminal completion marker.")
    checks = data if isinstance(data, list) else data.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError(suite + ": the receipt contains no check records.")
    return checks


def select_checks(rows, args):
    names = {row["name"] for row in rows}
    missing = [("check", value) for value in args.check if value not in names]
    missing += [("prefix", value) for value in args.prefix
                if not any(name.startswith(value) for name in names)]
    all_except = args.all_except
    selected = []
    for row in rows:
        name = row["name"]
        wanted = (args.all or
                  bool(all_except) and not any(name.startswith(value) for value in all_except) or
                  name in args.check or any(name.startswith(value) for value in args.prefix))
        if wanted:
            selected.append(row)
    return selected, missing


def id_boundary(value):
    """Translate one relay file and exact name into the existing runner boundary."""
    file_name, separator, check = value.partition("::")
    if not separator or not file_name or not check:
        raise ValueError("A relay id must contain FILE::NAME.")
    file = Path(file_name)
    if file.parts[:2] == ("transcription-pane", "tests"):
        file = REPO / file
    else:
        file = TESTS / file
    relative = file.resolve().relative_to(TESTS)
    if relative.name.endswith(".test.cjs"):
        return str(relative), [], check
    if relative == Path("conversation-harness-browser.js"):
        return None, ["conversation-faults"], check
    if relative.suffix == ".html":
        return None, [relative.stem], check
    raise ValueError("No existing runner boundary maps this file: " + file_name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    boundary = parser.add_mutually_exclusive_group(required=True)
    boundary.add_argument("--node", metavar="FILE")
    boundary.add_argument("--suite", action="append", default=[])
    boundary.add_argument("--id", action="append", default=[], metavar="FILE::NAME")
    parser.add_argument("--check", action="append", default=[])
    parser.add_argument("--prefix", action="append", default=[])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--all-except", action="append", default=[])
    args = parser.parse_args()
    if args.id and (len(args.id) != 1 or args.check or args.prefix or args.all or args.all_except):
        parser.error("--id must be given once per call and without another selector or boundary.")
    if not (args.id or args.check or args.prefix or args.all or args.all_except):
        parser.error("Name at least one check selector.")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    parent = scratch_root() / "named-checks"
    parent.mkdir(parents=True, exist_ok=True)
    receipt = Path(tempfile.mkdtemp(prefix="u26-", dir=parent))
    rows = []
    error = None
    command = []
    try:
        if args.id:
            args.node, args.suite, check = id_boundary(args.id[0])
            args.check = [check]
        if args.node:
            file = (TESTS / args.node).resolve()
            file.relative_to(TESTS)
            if not file.is_file():
                raise ValueError("The selected Node file does not exist: " + args.node)
            command = ["node", "--test", "--test-reporter=tap", str(file)]
        else:
            command = [sys.executable, str(TESTS / "run_browser_checks.py"),
                       "--real-time-markdown", "--receipt-dir", str(receipt)]
            for suite in args.suite:
                command += ["--suite", suite]
        process = subprocess.run(command, cwd=REPO, env=env, capture_output=True, text=True)
        (receipt / "runner.stdout").write_text(process.stdout)
        (receipt / "runner.stderr").write_text(process.stderr)
        if args.node:
            rows = [{**row, "boundary": args.node} for row in tap_checks(process.stdout)]
        else:
            summary_file = receipt / "browser.json"
            summary = json.loads(summary_file.read_text()) if summary_file.exists() else []
            for suite in args.suite:
                entry = next((row for row in summary if row.get("suite") == suite), None)
                if not entry or entry.get("non_run"):
                    raise ValueError(suite + ": the existing browser runner did not complete collection.")
                rows.extend({**row, "boundary": suite} for row in browser_checks(receipt, suite))
        if process.returncode not in (0, 1):
            raise ValueError("The existing runner stopped with exit " + str(process.returncode) + ".")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        error = str(exc)
    selected, missing = select_checks(rows, args)
    for row in selected:
        state = "PASS" if row.get("passed") is True else (
            "STOP" if row.get("failureKind") in ("interface absent", "unreachable", "unexecuted") else "FAIL")
        print(state + " · " + row["boundary"] + " · " + row["name"])
        if row.get("detail") is not None and state != "PASS":
            print(json.dumps(row["detail"], ensure_ascii=False))
    for kind, value in missing:
        print("MISSING · " + kind + " · " + value)
    if error:
        print("RUNNER ERROR · " + error)
    ok = not error and not missing and bool(selected) and all(row.get("passed") is True for row in selected)
    report = {"command": command, "selected": selected, "missing": missing, "error": error, "passed": ok}
    (receipt / "selection.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("Receipt · " + str(receipt))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
