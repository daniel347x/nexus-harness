"""Revision 4: real quick launch owners observe their intended native Locations.

Only external HTTP, Workflowy client and native host IPC leaves are replaced.
The baseline-compatible fixtures use Path.home() and QUICK_DIR; no new keyword
or missing constant is needed to expose the old wrong-catalog behavior.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

import pytest

import oc_backend
import oc_client
import oc_common
import oc_launch
import oc_quick
import oc_seat
import prompt_composer
from test_u2_k2_start_client_and_births import (
    _make_full_store,
    _seed_primary_and_programs,
)
from engine.alloc.store import Allocator


CONDUCTOR_MODEL = "openai/gpt-6.1-sol"
WORKER = "quick-sol61-fast-high"
WORKER_MODEL = "openai/gpt-6.1-sol-fast"


def _model(ref: str) -> dict:
    parts = oc_backend.model_parts(ref)
    return {"providerID": parts["provider"], "id": parts["model"]}


class _Response:
    def __init__(self, data, status=200):
        self.status = status
        self.data = json.dumps(data).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.data


@pytest.fixture
def location_world(tmp_path, monkeypatch):
    store, room = _make_full_store()
    env = _seed_primary_and_programs(store)
    worker_directory = str(tmp_path / "Worker space + & catalog")
    monkeypatch.setattr(oc_seat, "QUICK_DIR", Path(worker_directory))
    # Point the real auth reader at an invented private service file, not credentials.
    service = tmp_path / "service.json"
    service.write_text(json.dumps({"password": "private-test-password"}))
    monkeypatch.setattr(oc_client, "SERVICE_CONFIG", str(service))
    job = tmp_path / "job.md"
    job.write_text("Read this private assignment and return its result.")
    calls, wf_calls = [], []
    catalogs = {}
    agents = {}
    faults = {}
    world = SimpleNamespace(
        store=store, room=room, env=env, job=job, calls=calls, wf_calls=wf_calls,
        catalogs=catalogs, agents=agents, faults=faults,
        conductor_directory=str(Path.home()), worker_directory=worker_directory,
        mutate_worker_at_birth=False,
    )

    class WorkflowyClient:
        """Inert external client; real check_handles/create_home/write_root use it."""
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def call(self, family, verb, params):
            wf_calls.append((family, verb, params))
            if (family, verb) == ("node", "resolve"):
                data = {"match_count": 1, "uuid": "private-parent", "ap_id": "[ap:R4PARN]"}
            elif (family, verb) == ("anchor", "dock.create"):
                if world.mutate_worker_at_birth:
                    monkeypatch.setattr(oc_seat, "QUICK_DIR", tmp_path / "Later worker choice")
                data = {"detail": {"root_node_ids": ["private-root"]}}
            elif (family, verb) == ("anchor", "point.assign_id"):
                data = {"ap_id": "[ap:R4ROOT]"}
            elif (family, verb) == ("anchor", "point.capture"):
                data = {"ap_id": "[ap:R4JOB1]"}
            elif (family, verb) == ("node", "edit"):
                data = {"success": True}
            else:
                raise AssertionError((family, verb, params))
            return json.dumps(data)

    def urlopen(req, **kwargs):
        assert not kwargs, "The existing preflight adds no numeric timeout."
        url = urllib.parse.urlsplit(req.full_url)
        directory = urllib.parse.parse_qs(url.query).get("location[directory]", [None])[0]
        method, path = req.get_method(), url.path
        body = json.loads(req.data) if req.data else None
        calls.append((method, path, directory, body))
        fault = faults.get((path, directory))
        if fault == "transport":
            raise urllib.error.URLError("Private transport failure")
        if fault == "http":
            raise urllib.error.HTTPError(
                req.full_url, 503, "Private unavailable", {},
                io.BytesIO(b'{"_tag":"Unavailable","message":"Private unavailable"}'),
            )
        if method == "GET" and path in ("/api/model", "/api/agent"):
            data = (catalogs if path == "/api/model" else agents).get(directory, [])
            return _Response({"location": {"directory": directory or "/private/default"}, "data": data})
        if method == "POST" and path == "/api/session":
            count = sum(c[0:2] == ("POST", "/api/session") for c in calls)
            return _Response({"location": body["location"], "data": {"id": f"ses_r4_{count}"}})
        if method == "POST" and path.endswith("/fork"):
            return _Response({"location": {"directory": "/private/inherited"}, "data": {"id": "ses_r4_fork"}})
        if method == "PUT" and path.startswith("/api/experimental/session/") and "/instructions/entries/" in path:
            return _Response(None, status=204)
        raise AssertionError((method, path, directory, body))

    monkeypatch.setattr(oc_common, "Workflowy", WorkflowyClient)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    def serve_all():
        for directory in (None, world.conductor_directory, worker_directory):
            catalogs[directory] = [_model(CONDUCTOR_MODEL), _model(WORKER_MODEL)]
            agents[directory] = [{"name": WORKER}]

    def run(*, route="fresh", dry_run=False, full=False, model=CONDUCTOR_MODEL,
            variant="xhigh", worker=WORKER, exclusions="none", extra=()):
        parser = oc_quick.build_parser()
        argv = [
            "--parent", "[ap:R4PARN]", "--title", "Private Location proof",
            "--job", str(job), "--model", model, "--variant", variant,
            "--exclusions", exclusions, "--no-map", "--no-wait",
            "--authority", "[ap:R4AUTH]",
        ]
        if full:
            argv += ["--full"]
        else:
            argv += ["--route", route]
            if route == "fresh":
                argv += ["--worker", worker, "--row", "IMPL.primary"]
            elif route == "fork":
                argv += ["--fork-from", "ses_primary", "--before", "msg_cut", "--row", "IMPL.primary"]
        if dry_run:
            argv += ["--dry-run"]
        argv += list(extra)
        return oc_quick._run_quick(
            parser, parser.parse_args(argv), store=store, room=room, env=env,
            catalog=oc_seat.load_provider_catalog(),
        )

    world.run, world.serve_all = run, serve_all
    serve_all()
    # This is source/import evidence for every run, including the pre-fix replay.
    for module in (oc_quick, oc_launch, oc_seat, oc_client):
        assert Path(module.__file__).resolve().parent == Path(__file__).resolve().parent
    print("Imported launch owners from", Path(oc_quick.__file__).resolve().parent)
    try:
        yield world
    finally:
        store.close()


def _gets(world):
    return [(path, directory) for method, path, directory, _ in world.calls if method == "GET"]


def _assert_births(world, out):
    posts = [body for method, path, _, body in world.calls if (method, path) == ("POST", "/api/session")]
    assert _gets(world) == [
        ("/api/model", world.conductor_directory),
        ("/api/agent", world.worker_directory),
        ("/api/model", world.worker_directory),
    ]
    assert [p["location"]["directory"] for p in posts] == [
        world.worker_directory, world.conductor_directory,
    ]
    assert all("parentID" not in p for p in posts)
    assert posts[0]["model"] == {**_model(WORKER_MODEL), "variant": "high"}
    assert posts[1]["model"] == {**_model(CONDUCTOR_MODEL), "variant": "xhigh"}
    entries = [
        (path, body) for method, path, _, body in world.calls
        if method == "PUT" and "/instructions/entries/" in path
    ]
    assert entries == [(
        f"/api/experimental/session/{out['worker']['session']}/instructions/entries/launch-doctrine",
        {"value": prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"]},
    )]
    for role in ("conductor", "worker"):
        child = world.room.session(out[role]["session"], live=False)["data"]
        assert child["cwd"] is None and child["parent"] == "ses_primary"
        assert child["row"] == ("CONDUCTOR" if role == "conductor" else "IMPL.primary")
        assert child["effort"] == ("xhigh" if role == "conductor" else "high")
        message = world.room.message(out[role]["message_id"])["data"]
        assert message["to"] == out[role]["session"] and message["state"] == "waiting"
    lead = world.room.session(out["conductor"]["session"], live=False)["data"]
    assert lead["holds_seat"] and lead["seat_input"] == out["conductor"]["message_id"]
    assert any((f, v) == ("anchor", "dock.create") for f, v, _ in world.wf_calls)
    assert world.wf_calls[-1][0:2] == ("node", "edit")


def test_existing_preflight_uses_each_roles_unequal_location_catalogs(location_world):
    w = location_world
    w.catalogs[None] = []
    w.catalogs[w.conductor_directory] = [_model(CONDUCTOR_MODEL)]
    w.catalogs[w.worker_directory] = [_model(WORKER_MODEL)]
    w.agents[None] = []
    rc, out = w.run()
    assert rc == 0
    _assert_births(w, out)


@pytest.mark.parametrize("override_conductor", [False, True])
def test_preflight_and_real_create_share_owned_destinations(location_world, monkeypatch, tmp_path, override_conductor):
    w = location_world
    # The baseline path needs no absent constant. The additional assertion is post-fix.
    if override_conductor and hasattr(oc_launch, "CONDUCTOR_CWD"):
        w.conductor_directory = str(tmp_path / "Conductor space + & catalog")
        monkeypatch.setattr(oc_launch, "CONDUCTOR_CWD", Path(w.conductor_directory))
        w.serve_all()
    w.mutate_worker_at_birth = True
    rc, out = w.run()
    assert rc == 0
    _assert_births(w, out)
    assert str(oc_seat.QUICK_DIR) != w.worker_directory


@pytest.mark.parametrize("role", ["conductor", "worker"])
@pytest.mark.parametrize("observation, code", [
    ("default_only", "model_not_in_opencode"),
    ("empty", "model_not_in_opencode"),
    ("http", "opencode_model_check_failed"),
    ("transport", "opencode_model_check_failed"),
    ("object", "opencode_model_check_failed"),
    ("bad_entry", "opencode_model_check_failed"),
])
def test_intended_catalog_absence_and_errors_preserve_refusals(location_world, role, observation, code):
    w = location_world
    directory = w.conductor_directory if role == "conductor" else w.worker_directory
    if observation in ("http", "transport"):
        w.faults[("/api/model", directory)] = observation
        # The old default-scope error meaning is a separate preservation check.
        w.faults[("/api/model", None)] = observation
    else:
        value = {"wrong": "shape"} if observation == "object" else (
            [_model(CONDUCTOR_MODEL), "not a model entry"] if observation == "bad_entry" else []
        )
        w.catalogs[directory] = value
        if observation not in ("default_only", "empty"):
            w.catalogs[None] = value
    before = {t: w.store.read(f"SELECT * FROM {t}") for t in ("sessions", "programs", "messages")}
    with pytest.raises(oc_backend.SeatError) as caught:
        w.run()
    assert caught.value.code == code and caught.value.exit_code == oc_backend.EXIT_ERROR
    if code == "model_not_in_opencode":
        missing = CONDUCTOR_MODEL if role == "conductor" else WORKER_MODEL
        assert str(caught.value) == f"❌ OpenCode /api/model does not list {missing}"
    else:
        assert str(caught.value).startswith("❌ OpenCode /api/model read failed:")
    assert w.wf_calls == [] and all(c[0] == "GET" for c in w.calls)
    assert {t: w.store.read(f"SELECT * FROM {t}") for t in before} == before
    expected = [("/api/model", w.conductor_directory)]
    if role == "worker":
        expected += [("/api/agent", w.worker_directory), ("/api/model", w.worker_directory)]
    assert _gets(w) == expected


@pytest.mark.parametrize("observation, code", [
    ("intended_only", None),
    ("default_only", "agent_not_installed"),
    ("empty", "agent_not_installed"),
    ("object", "opencode_agent_check_failed"),
    ("http", "opencode_agent_check_failed"),
    ("transport", "opencode_agent_check_failed"),
    ("mixed_entries", None),
])
def test_agent_availability_uses_worker_location(location_world, observation, code):
    w = location_world
    before = {t: w.store.read(f"SELECT * FROM {t}") for t in ("sessions", "programs", "messages")}
    if observation == "intended_only":
        w.agents[None] = []
    elif observation in ("default_only", "empty"):
        w.agents[w.worker_directory] = []
    elif observation == "mixed_entries":
        w.agents[w.worker_directory] = [None, "ignored", {}, {"name": WORKER}]
    elif observation == "object":
        w.agents[w.worker_directory] = {"wrong": "shape"}
        w.agents[None] = {"wrong": "shape"}
    else:
        w.faults[("/api/agent", w.worker_directory)] = observation
        w.faults[("/api/agent", None)] = observation
    if code is None:
        rc, out = w.run()
        assert rc == 0
        _assert_births(w, out)
    else:
        with pytest.raises(oc_backend.SeatError) as caught:
            w.run()
        assert caught.value.code == code and caught.value.exit_code == oc_backend.EXIT_ERROR
        if code == "agent_not_installed":
            assert str(caught.value) == f"❌ OpenCode agent {WORKER!r} is not installed in /api/agent"
        elif observation == "object":
            assert str(caught.value) == f"❌ OpenCode /api/agent returned unexpected payload for {WORKER!r}"
        else:
            assert str(caught.value).startswith("❌ OpenCode /api/agent read failed while checking")
        assert w.wf_calls == []
        assert all(c[0] == "GET" for c in w.calls)
        assert {t: w.store.read(f"SELECT * FROM {t}") for t in before} == before
        assert _gets(w) == [
            ("/api/model", w.conductor_directory), ("/api/agent", w.worker_directory),
        ]


@pytest.mark.parametrize("route, full, dry_run", [
    ("fresh", False, False), ("fork", False, False),
    ("scouted", False, False), ("scouted", True, False),
    ("fresh", False, True), ("fork", False, True),
    ("scouted", False, True), ("scouted", True, True),
])
def test_existing_route_matrix_does_not_add_preflight(location_world, route, full, dry_run):
    w = location_world
    rc, out = w.run(route=route, full=full, dry_run=dry_run)
    assert rc == 0
    expected = [("/api/model", w.conductor_directory)]
    if route == "fresh" and not full:
        expected += [("/api/agent", w.worker_directory), ("/api/model", w.worker_directory)]
    assert _gets(w) == expected
    if dry_run:
        assert w.wf_calls == [] and all(c[0] == "GET" for c in w.calls)
    elif route == "fork":
        forks = [c for c in w.calls if c[1].endswith("/fork")]
        assert forks == [("POST", "/api/session/ses_primary/fork", None, {"before": "msg_cut"})]
        assert sum(c[0:2] == ("POST", "/api/session") for c in w.calls) == 1
        assert w.room.session(out["worker"]["session"], live=False)["data"]["cwd"] is None


@pytest.mark.parametrize("case", ["claude", "neon", "mixed_worker", "mixed_conductor", "host_alias", "exact", "variant", "guard", "allocator"])
def test_model_ref_variant_and_native_paths_are_unchanged(location_world, case, capsys):
    w = location_world
    if case in ("claude", "neon", "mixed_worker", "mixed_conductor"):
        model = "anthropic/claude-opus-5-5" if case in ("claude", "mixed_conductor") else (
            "antigravity/gemini-4-neon" if case == "neon" else CONDUCTOR_MODEL
        )
        worker = "quick-neon-xhigh" if case == "neon" else (
            "quick-opus55-xhigh" if case in ("claude", "mixed_worker") else WORKER
        )
        rc, out = w.run(model=model, worker=worker, dry_run=True, extra=("--allow-concurrent-neon",))
        assert rc == 0
        assert out["model"] == model and out["worker"] == worker
        expected = []
        if case == "mixed_worker":
            expected = [("/api/model", w.conductor_directory)]
        elif case == "mixed_conductor":
            expected = [("/api/agent", w.worker_directory), ("/api/model", w.worker_directory)]
        assert _gets(w) == expected and w.wf_calls == []
    elif case == "host_alias":
        # Even an OpenCode backend argument does not turn a host-only alias into an installed-agent gate.
        kwargs = {"conductor_backend": "opencode", "worker_backend": "opencode", "dry_run": True}
        if hasattr(oc_launch, "CONDUCTOR_CWD"):
            kwargs.update(conductor_directory=w.conductor_directory, worker_directory=w.worker_directory)
        oc_quick.check_runtimes("quick-neon-xhigh", CONDUCTOR_MODEL, "xhigh", **kwargs)
        assert _gets(w) == [("/api/model", w.conductor_directory)]
    elif case == "exact":
        w.catalogs[w.conductor_directory] = [{"providerID": "other", "id": "gpt-6.1-sol"}]
        w.catalogs[None] = w.catalogs[w.conductor_directory]
        with pytest.raises(oc_backend.SeatError) as caught:
            w.run(dry_run=True)
        assert caught.value.code == "model_not_in_opencode"
        assert _gets(w) == [("/api/model", w.conductor_directory)]
    elif case == "variant":
        # The catalog entry advertises no variants; presence is not a new variant validator.
        rc, _ = w.run(variant="max")
        assert rc == 0
        posts = [c[3] for c in w.calls if c[0:2] == ("POST", "/api/session")]
        assert posts[1]["model"] == {**_model(CONDUCTOR_MODEL), "variant": "max"}
    elif case == "guard":
        import gpt62_launch_guard
        if gpt62_launch_guard.WARNING_ONLY:
            with pytest.raises(oc_backend.SeatError) as caught:
                w.run(model="openai/gpt-6.2-sol", dry_run=True)
            assert caught.value.code == "model_not_in_opencode"
            assert "GPT-6.2 launch openai/gpt-6.2-sol" in capsys.readouterr().out
            assert _gets(w) == [("/api/model", w.conductor_directory)]
        else:
            with pytest.raises(SystemExit, match="GPT-6.2 launch"):
                w.run(model="openai/gpt-6.2-sol", dry_run=True)
            assert w.calls == []
        assert w.wf_calls == []
    else:
        # Requested Chinese worker is checked; the actual chooser walks to the private Sol rung.
        requested = "quick-ds41go-flash"
        ref = oc_backend.agent_front_matter(requested)["model"]
        for directory in (None, w.worker_directory):
            w.agents[directory] = [{"name": requested}]
            w.catalogs[directory] = [_model(CONDUCTOR_MODEL), _model(ref)]
        Allocator(w.store).create_ladder(
            row={"ladder_id": "r4-workers", "ladder_name": "workers", "scope_kind": "global",
                 "scope_key": "*", "roles_json": ["worker"], "enabled": 1, "pinned": 0},
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-sol61-xhigh"}],
            caller="ses_primary", env=w.env,
        )
        rc, out = w.run(worker=requested, exclusions="no-chinese")
        assert rc == 0
        assert _gets(w) == [
            ("/api/model", w.conductor_directory), ("/api/agent", w.worker_directory),
            ("/api/model", w.worker_directory),
        ]
        posts = [c[3] for c in w.calls if c[0:2] == ("POST", "/api/session")]
        assert posts[0]["agent"] == "quick-sol61-xhigh"
        assert posts[0]["model"] == {**_model(CONDUCTOR_MODEL), "variant": "xhigh"}
        assert out["worker"]["session"] == "ses_r4_1"
