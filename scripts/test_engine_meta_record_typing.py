"""First-sight kinds reuse the step's children loop; hourly placement never re-judges a kind."""
import pytest

from engine.meta import index, kinds, records
from engine.store import Store
from test_engine_meta import C1, P, T0, W1, build, card, socket_name


def tracked():
    meta, feeds, _ = build()
    feeds["records"].roots[P]["name"] = f"{P} Demo #prog-root"
    feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    assert meta.step(T0)["errors"] == []
    return meta, feeds


def created(feeds, children):
    feeds["records"].roots[P]["children"] = children
    feeds["journal"].append({"kind": "create", "outcome": "accepted", "parent": "root-uuid",
                              "target": children[0].get("id") if children else None})


def rows(meta):
    return [dict(row) for row in meta.store.read("SELECT * FROM meta_records ORDER BY ap")]


def test_new_ap_children_are_typed_once_in_the_existing_read(monkeypatch):
    meta, feeds = tracked()
    seen = []
    classify = kinds.classify

    def counted(node, ancestors=(), **kw):
        seen.append(node["id"])
        return classify(node, ancestors, **kw)

    monkeypatch.setattr(kinds, "classify", counted)
    children = [{"id": "human", "name": "[AP:hum] 🗣️ For the human #prog-human", "created": T0 * 1000},
                {"id": "citation", "name": "Cites [ap:OTHER] #prog-result"},
                {"id": "plain", "name": "No identity"}]
    created(feeds, children)
    reads = feeds["records"].reads
    assert meta.step(T0 + 5)["errors"] == []
    assert feeds["records"].reads == reads + 1 and seen == ["human"]
    before = rows(meta)
    assert len(before) == 1
    assert {key: before[0][key] for key in ("ap", "kind", "program", "source", "rule", "typed_at",
                                           "created_at", "seen_at", "node", "carriers")} == {
        "ap": "[ap:HUM]", "kind": "human", "program": P, "source": "inferred", "rule": "tag",
        "typed_at": T0 + 5, "created_at": T0, "seen_at": T0 + 5, "node": "human", "carriers": 1,
    }
    children[0]["name"] = "[ap:HUM] ⚖️ DECISION #prog-decision"
    created(feeds, children)
    assert meta.step(T0 + 10)["errors"] == []
    assert rows(meta) == before and seen == ["human"]


def test_unknown_is_stored_once_and_not_retried_as_a_guess(monkeypatch):
    meta, feeds = tracked()
    child = {"id": "unknown", "name": "[ap:MYSTERY] Unplaceable words"}
    created(feeds, [child])
    assert meta.step(T0 + 5)["errors"] == []
    before = rows(meta)
    assert before[0]["kind"] == "unknown" and before[0]["rule"] is None and before[0]["program"] == P

    def forbidden(*a, **kw):
        pytest.fail("a stored unknown must not be classified again")

    monkeypatch.setattr(kinds, "classify", forbidden)
    child["name"] += " #prog-human"
    created(feeds, [child])
    assert meta.step(T0 + 10)["errors"] == []
    assert rows(meta) == before


def test_first_seen_program_children_are_typed_but_cold_reads_never_type():
    child = {"id": "human", "name": "[ap:HUMAN] 🗣️ For the human #prog-human"}
    meta, feeds, _ = build(children=[child])
    feeds["records"].roots[P]["name"] = f"{P} Demo #prog-root"
    meta.program(P, fresh=True)
    assert not records.present(meta.store)
    feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    assert meta.step(T0)["errors"] == []
    assert rows(meta)[0]["ap"] == "[ap:HUMAN]" and rows(meta)[0]["kind"] == "human"


@pytest.mark.parametrize("conflict", [False, True])
def test_a_duplicate_ap_in_the_same_listing_has_no_chosen_node(conflict):
    meta, feeds = tracked()
    created(feeds, [{"id": "one", "name": "[ap:COPY] 🗣️ For the human #prog-human"},
                    {"id": "two", "name": "[AP:copy] " + ("⚖️ DECISION #prog-decision" if conflict
                                                         else "🗣️ For the human #prog-human")}])
    assert meta.step(T0 + 5)["errors"] == []
    assert (rows(meta)[0]["carriers"], rows(meta)[0]["node"]) == (2, None)
    assert rows(meta)[0]["kind"] == ("unknown" if conflict else "human")


@pytest.mark.parametrize("part", ["classify", "put"])
def test_a_typing_failure_is_named_without_stopping_the_pass_and_is_read_again(part, monkeypatch):
    meta, feeds = tracked()
    bad = {"id": "bad", "name": socket_name("BAD001", "build", 1)}
    good = {"id": "good", "name": "[ap:GOOD01] 🗣️ For the human #prog-human"}
    copy = {"id": "bad-copy", "name": "[ap:BAD001] ⚖️ DECISION #prog-decision"}
    created(feeds, [bad, good, copy])
    feeds["claude"].put(card(W1, socket="[ap:BAD001]", parent=C1, busy=True, created=T0 + 1))
    cursor = index.cursors(meta.store)["workflowy"]["cursor"]
    classify, put = kinds.classify, records.put

    def broken_classify(node, *a, **kw):
        if node["id"] == "bad":
            raise RuntimeError("cannot classify this record")
        return classify(node, *a, **kw)

    def broken_put(tx, batch):
        put(tx, batch[:1])  # a first judgment that reached the store is kept; the retry inserts only absent APs
        raise RuntimeError("cannot put record rows")

    with monkeypatch.context() as patch:
        patch.setattr(kinds if part == "classify" else records, part,
                      broken_classify if part == "classify" else broken_put)
        report = meta.step(T0 + 5)
    assert any(line.startswith("record kinds ") and "RuntimeError" in line for line in report["errors"])
    assert meta.session(W1).program == P and index.leg(meta.store, "[ap:BAD001]") is not None
    assert any(event["kind"] == "seat.started" and event["session"] == W1 for event in meta.store.events())
    assert index.cursors(meta.store)["workflowy"]["cursor"] == cursor
    assert [row["ap"] for row in rows(meta)] == (["[ap:GOOD01]"] if part == "classify" else ["[ap:BAD001]"])
    assert meta.step(T0 + 10)["errors"] == []
    assert [row["ap"] for row in rows(meta)] == ["[ap:BAD001]", "[ap:GOOD01]"]
    assert records.record(meta.store, "bad001")["kind"] == "unknown"  # no failed or conflicting carrier wins
    assert index.cursors(meta.store)["workflowy"]["cursor"] != cursor


@pytest.mark.parametrize("part", ["classify", "put"])
def test_first_seen_typing_failures_retry_without_another_workflowy_read(part, monkeypatch):
    child = {"id": "human", "name": "[ap:HUMAN] 🗣️ For the human #prog-human"}
    meta, feeds, _ = build(children=[child])
    feeds["records"].roots[P]["name"] = f"{P} Demo #prog-root"
    feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))

    def failed(*a, **kw):
        raise RuntimeError("first-sight typing failed")

    with monkeypatch.context() as patch:
        patch.setattr(kinds if part == "classify" else records, part, failed)
        report = meta.step(T0)
    assert any("record kinds" in line and "RuntimeError" in line for line in report["errors"])
    assert index.program(meta.store, P) is not None and records.record(meta.store, "human") is None
    reads = feeds["records"].reads
    assert meta.step(T0 + 5)["errors"] == []
    assert records.record(meta.store, "human")["kind"] == "human"
    assert feeds["records"].reads == reads


def test_the_children_loop_has_no_typing_cap():
    meta, feeds = tracked()
    children = [{"id": f"node-{n}", "name": f"[ap:RECORD{n}] 🗣️ For the human #prog-human"} for n in range(1201)]
    created(feeds, children)
    assert meta.step(T0 + 5)["errors"] == []
    assert len(rows(meta)) == len(children)


def test_carrier_reconcile_updates_only_live_placement_and_uses_the_shared_lookup(monkeypatch):
    from test_engine_records import typed
    from anchor_ids import lookup_ap
    import anchor_ids

    with Store.memory() as store:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [typed(ap=f"[ap:{ap}]", kind=kind, node="old", carriers=7)
                             for ap, kind in (("MISSING", "unknown"), ("SINGLE", "human"), ("DOUBLE", "socket"))])
        before = {row["ap"]: dict(row) for row in store.read("SELECT * FROM meta_records")}
        cache = [{"id": "one", "name": "[ap:SINGLE] Name changed #prog-decision"},
                 {"id": "copy-1", "name": "[ap:DOUBLE] Copy one"},
                 {"id": "copy-2", "name": "[AP:double] Copy two"},
                 {"id": "copy-2", "name": "[AP:double] Repeated UUID"},
                 {"id": "cite", "name": "A citation [ap:MISSING] is not a carrier"}]
        calls = []

        def counted(ap, nodes):
            calls.append(ap)
            return lookup_ap(ap, nodes)

        def forbidden(*a, **kw):
            pytest.fail("carrier reconciliation must never classify")

        monkeypatch.setattr(anchor_ids, "lookup_ap", counted)
        monkeypatch.setattr(kinds, "classify", forbidden)
        assert records.reconcile_carriers(store, cache, now=T0) == 3
        after = {row["ap"]: dict(row) for row in store.read("SELECT * FROM meta_records")}
        assert set(calls) == set(before)
        assert {ap: (row["carriers"], row["node"], row["seen_at"]) for ap, row in after.items()} == {
            "[ap:MISSING]": (0, None, T0), "[ap:SINGLE]": (1, "one", T0), "[ap:DOUBLE]": (2, None, T0),
        }
        for ap, row in after.items():
            assert {key: row[key] for key in row if key not in ("carriers", "node", "seen_at")} == {
                key: value for key, value in before[ap].items() if key not in ("carriers", "node", "seen_at")}
        assert not store.read("SELECT * FROM meta_retypes")
        assert records.reconcile_carriers(store, {"one": cache[0]}, now=T0 + 3600) == 3
        final = {row["ap"]: dict(row) for row in store.read("SELECT * FROM meta_records")}
        assert (final["[ap:DOUBLE]"]["carriers"], final["[ap:DOUBLE]"]["node"]) == (0, None)


def test_hourly_housekeeping_shares_one_snapshot_for_nested_and_outside_records(monkeypatch):
    from test_engine_keeper import keeper, memory_feeds
    from test_engine_seats import wired
    import oc_archive_cut

    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [])
    nodes = [{"id": "root", "name": f"{P} Demo #prog-root"},
             {"id": "folder", "name": "📁 Working notes", "parent_id": "root"},
             {"id": "nested", "name": "[ap:NESTED] Supporting words", "parent_id": "folder"},
             {"id": "unknown", "name": "[ap:UNKNOWN] Unplaceable", "parent_id": "root"},
             {"id": "page", "name": "[ap:PAGE] Outside every program"},
             {"id": "copy-a", "name": "[ap:COPIED] 🗣️ For the human #prog-human", "parent_id": "folder"},
             {"id": "copy-b", "name": "[ap:COPIED] 🗣️ For the human #prog-human", "parent_id": "folder"}]
    reads, calls = [], []
    backfill, reconcile_step = records.backfill_kinds, records.reconcile_carriers_step

    def snapshot():
        reads.append(True)
        return None, nodes

    def inferred(store, **kw):
        assert kw == {"snapshot": nodes, "archives": False, "source": "inferred", "write_limit": 500}
        assert kw["snapshot"] is nodes
        calls.append("infer")
        return backfill(store, **kw)

    def carriers(store, cmap, **kw):
        assert isinstance(cmap, dict)
        calls.append("carriers")
        return reconcile_step(store, cmap, **kw)

    monkeypatch.setattr(records, "backfill_kinds", inferred)
    monkeypatch.setattr(records, "reconcile_carriers_step", carriers)
    seats, _ = wired()
    k = keeper(seats, meta={"feeds": memory_feeds(), "snapshot": snapshot})
    # E3.2 runs one hourly piece per pass; drain the first hourly cycle (kinds infer + stepped carriers)
    for _ in range(len(k._hk_slots) + 2):
        res = k.run_pass(T0)
        assert "housekeeping" not in res["errors"]
    assert reads == [True] and calls == ["infer", "carriers"] and k.meta._kinds_cycle is None
    assert records.record(seats.store, "nested")["kind"] == "note"
    assert records.record(seats.store, "nested")["program"] == P
    assert records.record(seats.store, "page")["kind"] == "page"
    assert records.record(seats.store, "page")["program"] is None
    assert records.record(seats.store, "unknown")["kind"] == "unknown"
    assert {row["source"] for row in records.records(seats.store)} == {"inferred"}
    assert (records.record(seats.store, "copied")["carriers"], records.record(seats.store, "copied")["node"]) == (2, None)
    before = {row["ap"]: row for row in records.records(seats.store)}
    nodes[2]["name"] += " #prog-decision"  # neither kinds nor unknowns are guessed again on the next hourly pass
    nodes[3]["name"] += " #prog-human"
    nodes.pop()
    k.run_pass(T0 + 3599)
    assert reads == [True] and calls == ["infer", "carriers"]
    for _ in range(len(k._hk_slots) + 2):
        again = k.run_pass(T0 + 3600)
        assert "housekeeping" not in again["errors"]
    assert reads == [True, True] and calls == ["infer", "carriers", "infer", "carriers"]
    assert records.record(seats.store, "nested")["kind"] == before["[ap:NESTED]"]["kind"]
    assert records.record(seats.store, "unknown")["kind"] == "unknown"
    copied = records.record(seats.store, "copied")
    assert (copied["carriers"], copied["node"], copied["seen_at"]) == (1, "copy-a", T0 + 3600)


@pytest.mark.parametrize("part", ["snapshot", "infer", "carriers"])
def test_hourly_failures_are_named_on_the_heartbeat_and_other_work_runs(part, monkeypatch):
    from test_engine_keeper import keeper, memory_feeds
    from test_engine_seats import wired
    from test_engine_records import typed
    import oc_archive_cut

    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [])
    seats, _ = wired()
    records.ensure(seats.store)
    with seats.store.write("meta") as tx:
        records.put(tx, [typed(node="old")])
    nodes = [{"id": "new", "name": "[ap:RECORD] The carrier moved"}]
    seen = []

    def snapshot():
        seen.append("snapshot")
        if part == "snapshot":
            raise OSError("snapshot unreadable")
        return None, nodes

    infer, reconcile_step = records.backfill_kinds, records.reconcile_carriers_step

    def typing(store, **kw):
        seen.append("infer")
        if part == "infer":
            raise RuntimeError("typing failed")
        return infer(store, **kw)

    def carriers(store, cmap, **kw):
        seen.append("carriers")
        if part == "carriers":
            raise RuntimeError("carrier read failed")
        return reconcile_step(store, cmap, **kw)

    monkeypatch.setattr(records, "backfill_kinds", typing)
    monkeypatch.setattr(records, "reconcile_carriers_step", carriers)
    k = keeper(seats, meta={"feeds": memory_feeds(), "snapshot": snapshot})
    with seats.store.once("old:settled") as act:
        act.intend({}, owner_module="msg", intent_kind="send", target_key="old:settled")
        act.done("delivered", {})
    with seats.store.write("engine") as tx:
        tx.execute("UPDATE engine_once SET outcome_at=?", (T0 - 8 * 86400,))
    label = {"snapshot": "meta snapshot", "infer": "meta record kinds", "carriers": "meta carriers"}[part]
    caught = None
    for _ in range(len(k._hk_slots) + 2):
        report = k.run_pass(T0)
        if any(line.startswith(label + ": ") for line in report["errors"].get("housekeeping", [])):
            caught = report
            assert k.heartbeat()["ended_at"] is not None
            assert k.heartbeat()["errors"]["housekeeping"] == report["errors"]["housekeeping"]
    assert caught is not None
    assert not seats.store.read("SELECT 1 FROM engine_once WHERE key='old:settled'")
    assert seen == (["snapshot"] if part == "snapshot" else ["snapshot", "infer", "carriers"])
    if part == "infer":
        assert records.record(seats.store, "record")["node"] == "new"
    elif part == "snapshot":
        assert records.record(seats.store, "record")["node"] == "old"
