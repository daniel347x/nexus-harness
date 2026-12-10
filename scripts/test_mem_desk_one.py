"""`desk history --id` reads exactly one ruling, live from the Desk database (P2 cutover).

The retired Git day-folder listing and blob reads this file once pinned are gone with the
Store-3 read path; the surviving behaviour is the one-id selection itself.
"""
import json

import oc_desk
from test_mem_desk import cfg, desk, seed_run, seed_ruling  # noqa: F401


def test_one_ruling_reads_only_its_id_from_the_database(cfg, desk, capsys):
    seed_run(desk, refs=("B1.1", "B1.2"))
    first = seed_ruling(desk, ref="B1.1", outcome="settled")
    seed_ruling(desk, ref="B1.2", outcome="parked")
    assert oc_desk.cmd_history(oc_desk.build_parser().parse_args(
        ["history", "--id", first["id"].lower(), "--json"]), cfg) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["since"] == "one" and payload["id"] == first["id"] and payload["count"] == 1
    assert [row["id"] for row in payload["rulings"]] == [first["id"]]
    assert payload["rulings"][0]["outcome"] == "settled"
    assert payload["unreadable"] == []


def test_missing_ruling_is_an_empty_selection(cfg, desk, capsys):
    seed_run(desk)
    seed_ruling(desk)
    assert oc_desk.cmd_history(oc_desk.build_parser().parse_args(
        ["history", "--id", "DR-20261202-999", "--json"]), cfg) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["rulings"] == [] and payload["count"] == 0 and payload["unreadable"] == []
