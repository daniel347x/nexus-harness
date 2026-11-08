"""_HEADING_RE keeps display names clean: old ▸N tail, four-field tail, and no tail."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_sessions as S


def _heading(uuid: str, title: str, tail: str = "") -> str:
    return f"# [{uuid}] {title}" + (f" {tail}" if tail else "")


TITLE = "[ap:HUMAN1] 🗣️ For the human · audit #prog-human"


def test_heading_re_three_tails_leave_group3_the_name():
    old = _heading("11111111", TITLE, "▸0")
    new = _heading("22222222", TITLE, "▸0 · desc:0 · self:1.5KiB · tree:9.8KiB")
    bare = _heading("33333333-0000-0000-0000-000000000000", TITLE)
    unknown = _heading("44444444", TITLE, "▸?")

    for line in (old, new, bare, unknown):
        m = S._HEADING_RE.match(line)
        assert m, line
        assert m.group(3) == TITLE
        assert m.lastindex == 3

    assert S._HEADING_RE.match(old).group(1) == "#"
    assert S._HEADING_RE.match(old).group(2) == "11111111"
    assert S._HEADING_RE.match(bare).group(2) == "33333333-0000-0000-0000-000000000000"
    # A ▸ that is not the metrics token stays in the name; the four-field tail does not.
    mixed = _heading("55555555", "Note ▸ 2 of 3", "▸0 · desc:0 · self:1KiB · tree:1KiB")
    assert S._HEADING_RE.match(mixed).group(3) == "Note ▸ 2 of 3"


def test_index_human_reports_names_drop_every_tail():
    u = lambda n: f"{n:08x}-0000-0000-0000-000000000000"  # noqa: E731
    md = "\n".join([
        f"# [{u(1)}] [ap:PROGRM] 📦 Program #prog-root ▸3 · desc:3 · self:1KiB · tree:4KiB",
        f"## [{u(2)}] [ap:SOCK01] ⚡ QUICK · old tail ▸1",
        f"### [{u(3)}] [ap:HUMAN1] 🗣️ For the human · audit #prog-human ▸0",
        f"## [{u(4)}] [ap:SOCK02] ⚡ QUICK · new tail ▸1 · desc:1 · self:2KiB · tree:3KiB",
        f"### [{u(5)}] [ap:HUMAN2] 🗣️ For the human · audit #prog-human ▸0 · desc:0 · self:1.5KiB · tree:9.8KiB",
        f"## [{u(6)}] [ap:SOCK03] ⚡ QUICK · no tail",
        f"### [{u(7)}] [ap:HUMAN3] 🗣️ For the human · audit #prog-human",
    ])
    idx = S.index_human_reports(md)
    for sock in ("SOCK01", "SOCK02", "SOCK03"):
        name = idx[sock][0]["name"]
        assert name == "🗣️ For the human · audit"
        assert "▸" not in name
        assert "desc:" not in name and "self:" not in name and "tree:" not in name
    assert [r["ap"] for r in idx["SOCK01"]] == ["HUMAN1"]
    assert [r["ap"] for r in idx["SOCK02"]] == ["HUMAN2"]
    assert [r["ap"] for r in idx["SOCK03"]] == ["HUMAN3"]
    assert "PROGRM" not in idx
