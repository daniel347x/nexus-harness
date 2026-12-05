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


def test_a_duplicate_ap_in_the_same_listing_has_no_chosen_node():
    meta, feeds = tracked()
    created(feeds, [{"id": "one", "name": "[ap:COPY] 🗣️ For the human #prog-human"},
                    {"id": "two", "name": "[AP:copy] 🗣️ For the human #prog-human"}])
    assert meta.step(T0 + 5)["errors"] == []
    assert (rows(meta)[0]["carriers"], rows(meta)[0]["node"]) == (2, None)


@pytest.mark.parametrize("part", ["classify", "put"])
def test_a_typing_failure_is_named_without_stopping_the_pass_and_is_read_again(part, monkeypatch):
    meta, feeds = tracked()
    bad = {"id": "bad", "name": socket_name("BAD001", "build", 1)}
    good = {"id": "good", "name": "[ap:GOOD01] 🗣️ For the human #prog-human"}
    created(feeds, [bad, good])
    feeds["claude"].put(card(W1, socket="[ap:BAD001]", parent=C1, busy=True, created=T0 + 1))
    cursor = index.cursors(meta.store)["workflowy"]["cursor"]
    classify, put = kinds.classify, records.put

    def broken_classify(node, *a, **kw):
        if node["id"] == "bad":
            raise RuntimeError("cannot classify this record")
        return classify(node, *a, **kw)

    def broken_put(tx, batch):
        put(tx, batch[:1])  # even a failure after one insert must not leak a half-written typing batch
        raise RuntimeError("cannot put record rows")

    with monkeypatch.context() as patch:
        patch.setattr(kinds if part == "classify" else records, part,
                      broken_classify if part == "classify" else broken_put)
        report = meta.step(T0 + 5)
    assert any(line.startswith("record kinds ") and "RuntimeError" in line for line in report["errors"])
    assert meta.session(W1).program == P and index.leg(meta.store, "[ap:BAD001]") is not None
    assert any(event["kind"] == "seat.started" and event["session"] == W1 for event in meta.store.events())
    assert index.cursors(meta.store)["workflowy"]["cursor"] == cursor
    assert [row["ap"] for row in rows(meta)] == (["[ap:GOOD01]"] if part == "classify" else [])
    assert meta.step(T0 + 10)["errors"] == []
    assert [row["ap"] for row in rows(meta)] == ["[ap:BAD001]", "[ap:GOOD01]"]
    assert index.cursors(meta.store)["workflowy"]["cursor"] != cursor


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
