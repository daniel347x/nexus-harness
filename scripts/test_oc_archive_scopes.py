"""§8 topology, LG2 record roles, real-state shapes and candidate-local clocks."""
import json
import pytest
import oc_archive_cut as A


ROOT = {"id": "root", "name": "[ap:ROOT] Program", "note": ""}


def node(identifier, ap=None, parent="root", note="", modified=1, **kw):
    return {"id": identifier, "name": f"[ap:{ap or identifier.upper()}] record", "parent_id": parent,
            "note": note, "created_at": 1, "modified_at": modified, **kw}


def gate(**fields):
    return "```yaml\ngate_record: " + json.dumps(fields) + "\n```"


def final(identifier, scope, parent=None, modified=10, **fields):
    return node(identifier, parent=parent or scope, note=gate(artifact="Consolidation", kind="FINAL", status="accepted",
                                                            covers={"scope": f"[ap:{scope.upper()}]"}, **fields), modified=modified)


def plan(rows, **state):
    return A.plan_cut(ROOT, rows, {}, {"keep_writable": {"written": 2, "nodes": []}, "active_scopes": [], **state})


def moved(output):
    return {i for e in output["program"] + output["working"] for i in e["member_ids"]}


def kept(output):
    return {e["row"]["id"]: e for e in output["stays"]}


@pytest.mark.parametrize("raw,expected", [({"resolved": True}, True), ({"resolved": 1}, False),
    ({"status": "resolved"}, True), ({"status": "ReSoLvEd (accepted)"}, True),
    ({"status": "unresolved case"}, False), ({"status": "resolvedness"}, False),
    ({"status": "partial"}, False), ({"status": "running"}, False), ({}, False),
    ({"what": "resolved [ap:SOCKET]"}, False), ("resolved prose [ap:SOCKET]", False)])
def test_inflight_resolution_exact_field_rule_and_audit(raw, expected):
    output = plan([node("socket", note="## Result\ndone")], in_flight=[raw])
    assert output["scope_key"] == "active_scopes" and output["scope_value"] == []
    assert output["in_flight_rows"] == [{"raw": raw, "resolved": expected, "targets": []}]
    assert A.resolved_in_flight(raw) == expected


def test_inflight_only_targets_regions_not_prose_and_targetless_jobs():
    rows = [node(i, note="## Result\ndone") for i in ("socket", "target", "region", "prose")]
    raw = [{"socket": "[ap:SOCKET]", "target": "[ap:TARGET]", "write_regions": ["[ap:REGION]"],
            "status": "partial", "what": "[ap:PROSE] 7533d65f", "on_return": "[ap:PROSE]"},
           {"job": "BROAD18 bb0728b9", "status": "running"}]
    output = plan(rows, in_flight=raw)
    assert moved(output) == {"prose"}
    assert output["in_flight_rows"][0]["targets"] == ["socket", "target", "region"]
    assert output["in_flight_rows"][1]["targets"] == []
    assert any("in_flight_target_missing: row 1" in w for w in output["warnings"])


def test_largest_numeric_live_scope_suffix_and_mci_scalar_shape():
    wave = node("57c0f0fd-1111-2222-3333-444444444444", "WAVE03")
    purpose = node("p", "YOE0FA")
    raw = "57c0f0fd Wave 3 (OPEN; Purpose [ap:YOE0FA]; Working notes [ap:ROOT])"
    state = {"active_scopes": ["[ap:WRONG]"], "active_scopes_125": "[ap:WRONG]", "active_scopes_127": raw,
             "active_scopes_9": "[ap:WRONG]", "active_scopes_written_999": "[ap:WRONG]"}
    output = plan([wave, purpose], **state)
    assert output["scope_key"] == "active_scopes_127" and output["scope_value"] == raw
    assert output["scope_entries"][0]["primary_ids"] == [wave["id"]]
    extents = {c["id"]: c["extent"] for c in output["scope_entries"][0]["classifications"]}
    assert extents == {wave["id"]: "subtree", "p": "connective", "root": "connective"}
    assert not any("WRONG" in w for w in output["warnings"])


@pytest.mark.parametrize("scope_value", ["[ap:WAVE]", ["[ap:WAVE]"]])
def test_enclosing_scope_uses_accepted_final_anchors_without_title_words(scope_value):
    rows = [node("wave", name="[ap:WAVE] arbitrary"), node("closed", parent="wave"), final("f", "closed"),
            node("opened", parent="wave", note="## PARTIAL\nworking")]
    output = plan(rows, active_scopes=scope_value)
    assert output["scope_entries"][0]["classifications"][0]["extent"] == "connective"
    assert moved(output) == {"closed", "f"}
    assert "opened" in kept(output)


def test_plain_scope_ancestor_does_not_offer_sockets_the_existing_recheck_would_keep():
    rows = [node("wave"), node("opened", parent="wave"),
            node("working", parent="wave", name="[ap:WORKING] 📁 Working notes #wfy-ns--local"),
            node("socket", parent="working", note="## Result\ndone")]
    output = plan(rows, active_scopes=["[ap:WAVE] workbench [ap:WORKING]", "[ap:OPENED]"])
    assert output["scope_entries"][0]["classifications"][0]["extent"] == "connective"
    assert not moved(output)
    assert kept(output)["socket"]["reasons"] == ["active_scope_ancestor_not_proven_connective"]
    assert kept(output)["socket"]["keeps"][0]["source"] == "wave"
    assert output["summary"]["eligible"] == {"nodes": 0, "bytes": 0, "by_reason": {}}
    assert output["summary"]["kept"]["nodes"] == len(rows) + 1


def test_a_sibling_final_does_not_prove_a_leaf_but_a_candidate_local_final_still_does():
    rows = [node("wave"), node("closed", parent="wave"), final("f", "closed"),
            node("socket", parent="wave", note="## Result\ndone")]
    output = plan(rows, active_scopes=["[ap:WAVE]"])
    assert moved(output) == {"closed", "f"}
    assert kept(output)["socket"]["reasons"] == ["active_scope_ancestor_not_proven_connective"]


@pytest.mark.parametrize("primary", ["root", "dock"])
def test_root_and_dock_scope_ancestors_still_allow_finished_sockets(primary):
    rows = [node("dock", is_dock=True), node("socket", parent="dock", note="## Result\ndone")]
    output = plan(rows, active_scopes=[f"[ap:{primary.upper()}]"])
    assert moved(output) == {"socket"}


def test_missing_scope_key_continues_only_final_covered_candidates_hard_keeps_first():
    rows = [node("closed"), final("f", "closed"), node("socket", note="## Result\ndone")]
    state = {"keep_writable": {"written": 2, "nodes": []}}
    output = A.plan_cut(ROOT, rows, {}, state)
    assert "active_scopes_missing" in output["warnings"]
    assert moved(output) == {"closed", "f"}
    assert "socket" in kept(output)
    output = A.plan_cut(ROOT, rows, {}, {**state, "keep_writable": {"written": 2, "nodes": ["[ap:CLOSED]"]}})
    assert moved(output) == set()


@pytest.mark.parametrize("entry,expected", [("[ap:WAVE]", "connective"), ("subtree([ap:WAVE])", "subtree"),
    ("[ap:ROOT]", "connective"), ("[ap:DOCK]", "connective"), ("[ap:OPENED]", "subtree"),
    ("[ap:WAVE] supports [ap:OPENED]", "connective")])
def test_scope_extent_cases_and_wrapper_is_per_handle(entry, expected):
    rows = [node("wave"), node("closed", parent="wave"), final("f", "closed"), node("opened", parent="wave"),
            node("dock", is_dock=True)]
    output = plan(rows, active_scopes=[entry])
    assert output["scope_entries"][0]["classifications"][0]["extent"] == expected
    if entry.endswith("supports [ap:OPENED]"):
        assert output["scope_entries"][0]["classifications"][1]["extent"] == "connective"
    output = plan(rows, active_scopes=["[ap:WAVE] subtree([ap:OPENED]) [ap:DOCK]"])
    extents = {c["id"]: c["extent"] for c in output["scope_entries"][0]["classifications"]}
    assert extents == {"wave": "connective", "opened": "subtree", "dock": "connective"}


def test_swarm_exact_table_effective_extent_with_explicit_keep_precedence():
    wave = node("wave", "SPBYQO")
    working = node("1d8b43cc-1111-2222-3333-444444444444", "WNWAVE", parent="wave")
    rows = [wave, working]
    active = ["[ap:SPBYQO] Wave 2 OPEN, workbench 1d8b43cc"]
    scopes = [("u35", "R5TDBG", "90ed0718"), ("u37", "WTDMV4", "a0d3547c"),
              ("557c8277-1111-2222-3333-444444444444", "UNIT38", "d3d41d55"), ("u41", "UYTZZK", "5e067c81")]
    for identifier, ap, dock in scopes:
        rows.extend([node(identifier, ap, "wave"), node(dock + "-1111-2222-3333-444444444444", parent=identifier, is_dock=True)])
        active.append(("557c8277" if ap == "UNIT38" else f"[ap:{ap}]") + " OPEN, Implementation " + dock)
    keeps = ["XJGU2L", "caa600c0", "1514f31f", "IXW8WS", "X772BQ", "WEK1FK", "1d8b43cc", "CQW8Y5", "P27Y03", "2EY4WO", "XXE5U4", "XBOORK", "AESC29", "Y6OQ3C"]
    for token in keeps:
        if token == "1d8b43cc":
            continue
        identifier = token + "-1111-2222-3333-444444444444" if len(token) == 8 else token.lower()
        rows.append(node(identifier, token, note="## Result\ndone"))
    rows += [node("done", parent="wave"), final("f", "done")]
    output = plan(rows, active_scopes=active, keep_writable={"written": 2, "nodes": keeps})
    assert moved(output) == {"done", "f"}
    classifications = {c["id"]: c["extent"] for e in output["scope_entries"] for c in e["classifications"]}
    assert classifications["wave"] == "connective"
    assert len(classifications) == 10 and all(v == "subtree" for k, v in classifications.items() if k != "wave")
    assert len([r for r in output["tokens_read"] if r["field"] == "keep_writable"]) == 14
    assert output["scope_key"] == "active_scopes" and output["scope_value"] == active


def test_n02_prime_decision_lineage_children_exclusions_and_later_edit():
    scope = node("n02", "TU079L", modified=1792864300)
    certification = node("1e1f9c06-1111-2222-3333-444444444444", "PSEVN4", parent="n02",
                         note=gate(artifact="Decision"), modified=1792864433)
    human = node("7045b18d-1111-2222-3333-444444444444", "ZBKLBJ", parent=certification["id"], modified=1792864419)
    verdict = node("v", "DAH6TT", parent="n02", note=gate(artifact="Verdict"), modified=1792864360)
    result = node("r", "BZGCML", parent="n02", note=gate(artifact="Result"), modified=1792864360)
    audit = node("ba658cef-1111-2222-3333-444444444444", "AUDIT", parent="n02", modified=1792864361)
    terminal = node("ae39137b-1111-2222-3333-444444444444", "E45JKZ", parent="n02", modified=1792864425,
        note=gate(artifact="Consolidation", kind="FINAL", status="accepted", covers={"scope": "[ap:TU079L] and [ap:DAH6TT]", "rows": ["[ap:PSEVN4]", "[ap:DAH6TT]", "[ap:BZGCML]", "ba658cef"]},
                  accepted={"decision": "none (SELECT)"}, sources=["[ap:PSEVN4]"], evidence=["[ap:PSEVN4]"]))
    rows = [scope, terminal, certification, human, verdict, result, audit]
    output = plan(rows)
    close = output["closures"]["n02"]
    assert close["close_at"] == 1792864433
    assert set(close["lineage"]) == {terminal["id"], certification["id"], human["id"]}
    assert set(output["closures"]) == {"n02"}  # later scope tokens are references
    assert moved(output) == {r["id"] for r in rows}
    assert [e["row"]["id"] for e in output["program"]] == ["n02"]
    later = {**audit, "modified_at": 1792864434}
    output = plan([scope, terminal, certification, human, verdict, result, later])
    assert "later_edit_after_close" in kept(output)["n02"]["reasons"]
    assert audit["id"] not in moved(output)
    assert terminal["id"] not in moved(output) and certification["id"] not in moved(output)


@pytest.mark.parametrize("note,closed", [("## Result\ndone", True), ("## Result\ndone\n## PARTIAL\nunfinished", False),
    ("## PARTIAL\nold\n## Result\ndone", True), ("```md\n## Result\n```", False), ("done label", False)])
def test_socket_completion_actual_section_not_title(note, closed):
    output = plan([node("socket", name="[ap:SOCKET] RESULT · done", note=note)])
    assert ("socket" in moved(output)) == closed


def test_final_dispatch_decoy_prefix_and_quoted_example_do_not_close_scope():
    notes = ["```yaml\ndispatch: {artifact: Consolidation, kind: FINAL, status: accepted, scope: '[ap:UNIT]'}\n```",
             gate(artifact="Consolidation", kind="PREFIX", status="accepted", scope="[ap:UNIT]"),
             "> ```yaml\n> gate_record: {artifact: Consolidation, kind: FINAL, status: accepted, scope: '[ap:UNIT]'}\n> ```"]
    for note in notes:
        output = plan([node("unit"), node("f", parent="unit", name=A.FINAL, note=note)])
        assert output["closures"] == {} and moved(output) == set()


def test_nested_maximal_nonoverlap_hard_keep_paths_and_resumed_projection():
    rows = [node("wave"), final("wf", "wave", modified=20), node("done", parent="wave"), final("df", "done"),
            node("opened", parent="wave"), node("hot", parent="opened")]
    output = plan(rows, active_scopes=["[ap:WAVE]", "[ap:OPENED]"])
    assert "wave" in kept(output) and kept(output)["wave"]["extent"] == "connective"
    assert {"done", "df"} <= moved(output) and not {"opened", "hot"} & moved(output)
    roots = {e["row"]["id"] for e in output["program"] + output["working"]}
    assert "done" in roots and "df" not in roots
    resumed = plan([r for r in rows if r["id"] not in moved(output)], active_scopes=["[ap:WAVE]", "[ap:OPENED]"])
    assert moved(resumed) == set()


def test_root_fixture_tags_do_not_make_closed_wave_purpose_a_standing_fixture():
    rows = [node("wave"), final("f", "wave"), node("purpose", parent="wave", name="[ap:PURPOSE] Purpose #prog-skyview--expand"),
            node("sky", name="[ap:SKY] SkyView #prog-skyview--expand")]
    output = plan(rows)
    assert moved(output) == {"wave", "f", "purpose"}
    assert "SkyView" in kept(output)["sky"]["reasons"]
    output = plan(rows, keep_writable={"written": 2, "nodes": ["[ap:PURPOSE]"]})
    assert moved(output) == set() and "keep_writable" in kept(output)["purpose"]["reasons"]


def test_explicit_target_region_field_variants_not_version_or_prose():
    rows = [node(i, note="## Result\ndone") for i in ("target", "region", "prose")]
    output = plan(rows, in_flight=[{"target_regions": "[ap:TARGET]", "region_handle": "[ap:REGION]",
                                 "target_version": "[ap:PROSE]", "region_note": "[ap:PROSE]", "what": "[ap:PROSE]"}])
    assert moved(output) == {"prose"}
    assert output["in_flight_rows"][0]["targets"] == ["target", "region"]


def test_structured_scope_entry_keeps_its_open_unit_supports_and_subtrees():
    """Conversation view's shape {primary, supports, subtree, label, note}: once read as no handle at all."""
    rows = [node("unit"), node("impl", parent="unit", is_dock=True),
            node("leg", parent="impl", note="## Result\ndone"), node("cont", parent="impl", note="## Result\ncontinues"),
            node("unitfinal", parent="unit"), final("uf", "unitfinal"),
            node("support", note="## Result\ndone"), node("supchild", parent="support", note="## Result\ndone"),
            node("extra", note="## Result\ndone"), node("extrachild", parent="extra", note="## Result\ndone"),
            node("cited", note="## Result\ndone")]
    entry = {"primary": "[ap:UNIT]", "supports": ["[ap:SUPPORT]", "[ap:IMPL]"], "subtree": ["[ap:EXTRA]"],
             "label": "U21 accepted PREFIX", "note": "Accepted frontier [ap:CITED] rev 1"}
    output = plan(rows, active_scopes=[entry])
    assert not any("no handle in entry" in w for w in output["warnings"])
    assert output["scope_entries"][0]["terminal_primary_ids"] == ["unit"]
    extents = {c["id"]: c["extent"] for c in output["scope_entries"][0]["classifications"]}
    assert extents == {"unit": "subtree", "support": "connective", "impl": "subtree", "extra": "subtree"}
    # The open unit stays whole, its FINAL-closed piece included; a support keeps only itself; prose is not mined.
    assert moved(output) == {"supchild", "cited"}
    assert {"leg", "cont", "unitfinal", "uf", "support", "extra", "extrachild"} <= set(kept(output))
    plain = plan(rows, active_scopes=["[ap:UNIT] [ap:SUPPORT] [ap:IMPL] subtree([ap:EXTRA])"])
    assert {"leg", "cont"} <= set(kept(plain))  # the string grammar it mirrors keeps the open legs too
