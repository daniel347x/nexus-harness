"""Source-data checks for current card and HTML report teaching; no live report acts."""
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _text(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def test_card_guide_result_examples_keep_explicit_state_and_report_disposition():
    guide = _text("docs/program-cards.md")
    assert 'oc.sh card "[ap:P]" --result-file F --done --report "[ap:ID]"' in guide
    assert 'oc.sh card "[ap:P]" --result-file F --done --no-report-file WHY' in guide
    assert 'oc.sh card "[ap:P]" --result-file F\n' not in guide
    source = _text("scripts/oc_card.py")
    assert 'if args.result is not None and args.state not in ("done", "halted"):' in source
    assert 'if state == "done" and DONE_NEEDS_REPORT and report is None and no_report is None:' in _text(
        "scripts/program_cards.py"
    )


def test_card_guide_names_the_shared_owed_actor_loader():
    guide = _text("docs/program-cards.md")
    assert "`config/actors.toml`, loaded by `scripts/actors_vocab.py`" in guide
    assert "The actors vocabulary lives in `engine/msg/vocab.py`." not in guide
    assert "from actors_vocab import format_owed_prefix, normalize_owed_owners" in _text(
        "scripts/engine/prog/cards.py"
    )


def test_card_diagram_keeps_content_reads_distinct_from_retained_state_authority():
    diagram = _text("docs/architecture/opc-cards-reports.md")
    assert "retained card and report facts are not imported from Workflowy" in diagram
    assert "Report heads and generated human lines are read for exact content-preserving edits" in diagram
    assert "zero state is read back from Workflowy" not in diagram
    assert "note = await oc_seal.read_note(wf, report_ap)" in _text("scripts/oc_html.py")


def test_card_diagram_labels_region_edits_without_a_blanket_read_ban():
    diagram = _text("docs/architecture/opc-cards-reports.md")
    assert "never derive retained facts from the note" in diagram
    assert "(report head, human line, board row); never read back" not in diagram
    source = _text("scripts/oc_html.py")
    assert "await oc_seal.edit_note(wf, report_ap, search, new_head + separator)" in source
    assert "note = await oc_seal.read_note(wf, page)" in source


def test_card_diagram_html_synopsis_separates_open_and_land_operands():
    diagram = _text("docs/architecture/opc-cards-reports.md")
    assert "html open --about REF --name-file N --trigger KIND" in diagram
    assert "html land REPORT" in diagram
    assert "oc.sh html open | land (--program, --words)" not in diagram
    source = _text("scripts/oc_html.py")
    assert 'opened.add_argument("--about", required=True)' in source
    assert 'prose_flag(opened, "--name", required=True)' in source
    assert 'opened.add_argument("--trigger", required=True, choices=TRIGGERS)' in source
    assert 'landed.add_argument("report")' in source
