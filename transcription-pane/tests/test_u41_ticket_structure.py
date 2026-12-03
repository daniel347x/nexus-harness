"""Guard U41's origin rule: only an origin mints a ticket, and every continuation
carries its origin's, so no publish or Send reaches a Manager Dan chose away from.

Authority: contract [ap:0H5TU5] section 6; plan [ap:2K8EKW] rev 14 SD4 and P1;
DECISION [ap:AP3C4W]. These are P1.32, P1.41 and P1.46-P1.49 unchanged in logic.
A later unit deliberately changing this structure changes these tests under its
own ruling, never to turn a red green.
"""

from pathlib import Path
import re


STATIC = Path(__file__).resolve().parents[1] / "static"


def test_p1_32_launch_fence_always_receives_its_origins_ticket():
    E = [
        (str(f), i + 1, l)
        for f in sorted(STATIC.rglob("*"))
        if f.is_file()
        for i, l in enumerate(f.read_text(encoding="utf-8", errors="replace").split("\n"))
        if re.search(r"launchFence\([^,()]*\)", l)
    ]
    assert not E, "\n".join(f"{f}:{i}:{l}" for f, i, l in E)


def test_p1_41_restore_once_at_page_start_before_await():
    L = (STATIC / "app.js").read_text(encoding="utf-8").split("\n")
    D = [(i, m.group(2)) for i, l in enumerate(L)
         for m in [re.match(r"(async )?function (\w+)", l)] if m]
    C = [i for i, l in enumerate(L)
         if "restoreLaunch(" in l and not l.startswith("function restoreLaunch(")]
    E = [(i, f) for i in C
         for d, f in [max([x for x in D if x[0] <= i], default=(0, None))]
         if f != "initializeTargetState" or any(
             re.search(r"\bawait\b", s)
             for s in L[d:i] + [L[i][:L[i].index("restoreLaunch(")]])]
    assert not E and len(C) == 1, "\n".join(
        [f"{i + 1} {f} {L[i].strip()[:120]}" for i, f in E]
        + [f"Expected one restoration call; found {len(C)}"])


def test_p1_46_no_minting_defaults_except_direct_call_fallbacks():
    L = (STATIC / "app.js").read_text(encoding="utf-8").split("\n")
    OK = {("acceptClaudeTarget", "fence"),
          ("acceptOpenCodeManager", "expectedRevision"),
          ("acceptOpenCodeManager", "fence"),
          ("recoverClaudeTarget", "ticket")}
    P = re.compile(r"choiceTicket\(|choiceFence\(|state\.(targetRevision|pendingTarget|choiceEpoch)")
    E = [(i + 1, m.group(2), q.split("=")[0].strip())
         for i, l in enumerate(L)
         for m in [re.match(r"(async )?function (\w+)\((.*)\)\s*\{", l)] if m
         for q in re.split(r",(?![^()]*\))", m.group(3))
         if "=" in q and P.search(q.split("=", 1)[1])
         and (m.group(2), q.split("=")[0].strip()) not in OK] + [
             (i + 1, "choiceFence", l.strip()[:60])
             for i, l in enumerate(L) if "choiceFence" in l]
    assert not E, "\n".join(" ".join(map(str, e)) for e in E)


def test_p1_47_mint_before_first_await_without_a_ticket_parameter():
    L = (STATIC / "app.js").read_text(encoding="utf-8").split("\n")
    D = [(i, m.group(2), m.group(3)) for i, l in enumerate(L)
         for m in [re.match(r"(async )?function (\w+)\((.*?)\)\s*\{", l)] if m]
    C = [i for i, l in enumerate(L) if "choiceTicket(" in l
         and not re.match(r"(async )?function ", l) and not l.lstrip().startswith("//")]
    E = [(i + 1, f, L[i].strip()[:100]) for i in C
         for d, f, a in [max([x for x in D if x[0] <= i], default=(0, None, ""))]
         if re.search(r"\b(ticket|fence)\b", a)
         or any(re.search(r"\bawait\b", s)
                for s in L[d + 1:i] + [L[i][:L[i].index("choiceTicket(")]])
         or (f == "launchTicket" and "launchChosenAway(" not in L[i][:L[i].index("choiceTicket(")])]
    assert not E and C, "\n".join(
        [" ".join(map(str, e)) for e in E] + ([] if C else ["No choiceTicket mint found"]))


def test_p1_48_ticket_holders_never_call_a_minter_after_await():
    L = (STATIC / "app.js").read_text(encoding="utf-8").split("\n")
    D = [(i, m.group(2), m.group(3)) for i, l in enumerate(L)
         for m in [re.match(r"(async )?function (\w+)\((.*?)\)\s*\{", l)] if m] + [(len(L), None, "")]
    G = lambda i: [x for x in D if x[0] <= i][-1]
    M = {G(i)[1] for i, l in enumerate(L)
         if re.search(r"choiceTicket\(|choiceFence\(", l)
         and not re.match(r"(async )?function ", l)
         and not l.lstrip().startswith("//")} - {"pollClaudeManager", "adoptOpenCodeLaunch", "launchTicket"}
    E = [(j + 1, f, n) for k, (d, f, a) in enumerate(D[:-1])
         for B in [L[d + 1:D[k + 1][0]]]
         if f in M or re.search(r"\b(ticket|fence)\b", a) or any("launchTicket(" in s for s in B)
         for w in [next((t for t, s in enumerate(B) if re.search(r"\bawait\b", s)), None)]
         if w is not None for j in range(d + 1 + w, D[k + 1][0])
         if not L[j].lstrip().startswith("//")
         for n in re.findall(r"\b(\w+)\(", L[j] if j > d + 1 + w else " ".join(L[j].split("await")[2:]))
         if n in M]
    assert not E, "\n".join(" ".join(map(str, e)) for e in E)


def test_p1_49_every_publish_and_recovery_call_carries_its_ticket():
    P = {
        "acceptClaudeTarget": r"acceptClaudeTarget\(\s*[^,]+,\s*([\w.]+)\.revision\s*,.*?,\s*(?:true|false)\s*,\s*([\w.]+)\s*\)",
        "acceptOpenCodeManager": r"acceptOpenCodeManager\(\s*[^,]+,\s*([\w.]+)\.revision\s*,.*?,\s*(?:true|false)\s*,\s*(?:[\w.]+)\s*,\s*([\w.]+)\s*\)",
        "recoverClaudeTarget": r"recoverClaudeTarget\(\s*()([\w.]+)\s*\)",
    }
    E = []
    [E.append((str(f), i + 1, l.strip()[:110]))
     for f in sorted(STATIC.glob("*.js"))
     for i, l in enumerate(f.read_text(encoding="utf-8").split("\n"))
     if not l.lstrip().startswith("//") and not re.match(r"(async )?function ", l)
     for n in re.findall(r"\b(acceptClaudeTarget|acceptOpenCodeManager|recoverClaudeTarget)\(", l)
     for m in [re.search(P[n], l)]
     if not m or not re.search(r"(^|\.)(ticket|start)$", m.group(2))
     or (m.group(1) and m.group(1) != m.group(2) and m.group(1) + ".ticket" != m.group(2))]
    assert not E, "\n".join(" ".join(map(str, e)) for e in E)
