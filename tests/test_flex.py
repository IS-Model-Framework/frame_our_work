"""Exercise real Git/SQLite and the XSpace reader with a synthetic, offline shared pool."""

import gzip
import json
import os
import zipfile
from pathlib import Path

import pytest

from fow.api.http import FowApi
from fow.packed import campaign, metrics, workspace
from fow.packed.bridge import job_number
from fow.packed.campaign import PROFILE, last
from fow.packed.workspace import CONFIG, git
from fow.store import FowStore, StoreError


def _git_fixture_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    target = repo / CONFIG
    target.parent.mkdir(parents=True)
    target.write_text("packed: {}\n")
    git(repo, "add", ".")
    git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "fixture",
    )
    return repo, git(repo, "rev-parse", "HEAD")


def test_describe_lists_local_branches_without_a_checked_out_perf_branch(tmp_path, monkeypatch):
    repo, revision = _git_fixture_repo(tmp_path)
    monkeypatch.setenv("FOW_PALLAS_REPO", str(repo))
    monkeypatch.setattr(workspace, "REVISION", revision)

    desc = workspace.Workspace().describe()

    assert desc["supported"] is True
    assert desc["branches"] == {"main": revision}


def test_empty_legacy_base_branch_does_not_block_contract_preview(tmp_path, monkeypatch):
    repo, revision = _git_fixture_repo(tmp_path)
    monkeypatch.setenv("FOW_PALLAS_REPO", str(repo))
    monkeypatch.setattr(workspace, "REVISION", revision)
    monkeypatch.setattr(campaign, "REVISION", revision)
    store = FowStore(tmp_path / "state.db")
    api = FowApi(store)
    try:
        status, work = api.dispatch(
            "POST",
            "/api/v2/works",
            {
                "title": "Flex",
                "objective": "Faster",
                "profile": PROFILE,
                "maxTrials": 1,
                "targetRatio": 0.95,
                "minRooflinePct": 0,
                "repo": os.path.realpath(repo),
                "baseBranch": "",
                "branch": "fow/contract-preview",
            },
        )
        assert status == 201, work
        assert work["draft"]["preview"]["workload"]["baseBranch"] == "perf/flex"
    finally:
        api.executor.close()
        store.close()


def test_roofline_is_per_case():
    rows = [metrics.roof(lengths) for lengths in metrics.PACKED.values()]
    assert len(rows) == 16 and all(sum(s) == 8192 for s in metrics.PACKED.values())
    assert sum(p["bound"] == "HBM" for p in rows) == 11
    assert sum(p["idealMs"] for p in rows) == pytest.approx(11.7452772876)
    assert sum(p["idealMs"] for p in rows) > max(
        sum(p["computeMs"] for p in rows), sum(p["memoryMs"] for p in rows)
    )


def test_job_number_requires_one_unambiguous_id():
    assert job_number("Job ID: \033[32m1726\033[0m") == 1726
    assert job_number("job #35: /tpu/jobs/35") == 35
    for msg in ("GPU 22", "job 2; job 3"):
        with pytest.raises(ValueError):
            job_number(msg)


def varint(n):
    return bytes([n]) if n < 128 else bytes([(n & 127) | 128]) + varint(n >> 7)


def field(key, value):
    if isinstance(value, int):
        return varint(key * 8) + varint(value)
    return varint(key * 8 + 2) + varint(len(value)) + value


def device_profile(ms):
    entry = field(1, 1) + field(2, field(2, b"flex_attention_fwd"))
    line = field(2, b"XLA Ops") + field(4, field(1, 1) + field(3, int(ms * 1e9))) * 180
    return gzip.compress(field(1, field(2, b"/device:TPU:0") + field(3, line) + field(4, entry)))


def measurements(root, request, *, repeat=False, regress=False):
    for name, n in request["heads"].items():
        ms = 3 if name == "base" else 4 if regress else 2
        trace = device_profile(ms)
        (root / f"{name}-off.xplane.pb.gz").write_bytes(trace)
        seed = 0 if repeat else request["seed"]
        result = dict(
            case=name,
            source=request["revision"],
            request=metrics.sha(metrics.request_bytes(request)),
            complete=True,
            gates_passed=True,
            device="TPU v6 lite",
            shape=metrics.SHAPE,
            jax="0.11.2",
            jaxlib="0.11.2",
            libtpu="fixture",
            tolerance={"atol": 0.01, "rtol": 0.01},
            aot_off={"files": ["off"]},
            aot_on={"files": ["on"]},
            q_minor=n == 16,
            dtype="bfloat16",
            causal=True,
            return_lse=False,
            contiguous_segments=True,
            tiling=dict(
                dma_heads=n,
                q_dma_tile=512,
                kv_dma_tile=512,
                q_compute_tile=512,
                kv_compute_tile=512,
                q_compute_heads=n,
                kv_compute_heads=n,
            ),
            xprof={"sha256": metrics.sha(trace), "events": 180},
            input_hashes=[metrics.sha(f"{i}:{seed}".encode()) for i in range(3)],
            results=[],
        )
        for sample, lens in (
            metrics.PACKED | {"align_512": [512] * 16, "align_1024": [1024] * 8}
        ).items():
            result["results"].append(
                dict(
                    name=sample,
                    lengths=lens,
                    gate=dict(name=sample, lse_max_abs=0.001),
                    metrics=dict(useful_flops=metrics.roof(lens)["usefulFlops"]),
                    timing=dict(
                        samples_ms=[ms + 1] * 20,
                        kernel_samples_ms=[ms] * 10,
                        median_ms=ms + 1,
                        kernel_p50_ms=ms,
                    ),
                )
            )
        (root / f"{name}-results.json").write_text(json.dumps(result))


@pytest.fixture
def lab(tmp_path, monkeypatch, request):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "perf/flex")
    target = repo / CONFIG
    target.parent.mkdir(parents=True)
    target.write_text(
        "  packed:\n    dma_heads: 16\n    q_compute_heads: 16\n    kv_compute_heads: 16\n"
    )
    for name in ("jax_ops", "benchmarks", "tools"):
        (repo / name).mkdir()
        (repo / name / "file.py").write_text("# tracked")
    git(repo, "add", ".")
    git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "fixture",
    )
    rev = git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(campaign, "REVISION", rev)
    monkeypatch.setattr(workspace, "REVISION", rev)
    monkeypatch.setenv("FOW_USER_HANDLE", "qihang")
    monkeypatch.setenv("FOW_PALLAS_REPO", str(repo))
    monkeypatch.setenv("FOW_RUN_ROOT", str(tmp_path / "run"))
    monkeypatch.setenv("FOW_FLEX_BUNDLE", "/models/bundle.tar")
    target.write_text("keep my edits")
    (repo / "tools" / "secret").write_text("untracked")
    store = FowStore(tmp_path / "state.db")
    api = FowApi(store)
    options = getattr(request, "param", {})
    routes = {}
    if options.get("models"):
        for name in ("initial", "feedback"):
            ref = api.executor.providers.add(
                dict(
                    base="https://example.org/v1", model=name, wire="responses", apiKey="temporary"
                )
            )
            routes[name] = dict(id=ref, model=name)
    code, w = api.dispatch(
        "POST",
        "/api/v2/works",
        dict(
            title="Flex",
            objective="Faster",
            profile=PROFILE,
            maxTrials=options.get("budget", 1),
            targetRatio=0.95,
            minRooflinePct=options.get("roof", 0),
            choices=options.get("choices"),
            branch=options.get("branch"),
            models=routes,
        ),
    )
    assert code == 201, w
    code, w = api.dispatch(
        "POST",
        "/api/v2/works/" + w["work_id"] + "/contract/freeze",
        dict(confirmed=True, digest=w["draft"]["digest"], version=w["version"]),
    )
    assert code == 200, w
    for action, body in (
        (
            "observe",
            {"evidence": {"profile": "flex", "revision": rev}, "evidenceId": "flex-obs", "environmentDigest": "flex-env"},
        ),
        ("suggest", {"suggestion": {"operation": "local"}}),
        ("approve", {"scope": "local", "rollback": {"action": "restore", "checkpoint": "flex-cp"}}),
    ):
        code, result = api.dispatch(
            "POST", f"/api/v2/works/{w['work_id']}/execution-gate/{action}", body
        )
        assert code == 200, result
        w = result["work"]
    jobs = []
    settings = {"repeat": False, "regress": False}

    def pool(op, folder=None, name=None, job=None):
        if op == "probe":
            return {"reachable": True}
        if op == "launch":
            assert name.startswith("qihang-fow-flex-")
            assert (folder / "shared.yaml").read_text().splitlines()[0] == f"name: {name}"
            assert json.loads((folder / "payload/request.json").read_bytes())["name"] == name
            jobs.append(name)
            if settings.get("unknown"):
                raise StoreError("connection lost")
            return {"job": len(jobs)}
        assert op == "observe" and jobs[job - 1] == name
        req = json.loads((folder / "payload/request.json").read_bytes())
        assert req["name"] == name
        measurements(folder, req, repeat=settings["repeat"], regress=settings["regress"])
        return {"status": settings.get("status", "SUCCEEDED")}

    monkeypatch.setattr(campaign, "sky", pool)

    def run(action, expected=200, **data):
        nonlocal w
        body = {"version": w["version"], **data}
        status, result = api.dispatch("POST", f"/api/v2/works/{w['work_id']}/{action}", body)
        assert status == expected, result
        w = store.get_work(w["work_id"])
        return w

    def restart():
        nonlocal api, store
        store.close()
        store = FowStore(tmp_path / "state.db")
        api = FowApi(store)

    def rearm_gate():
        nonlocal w
        for action, body in (
            (
                "observe",
                {"evidence": {"profile": "flex", "revision": rev, "rearmed": True}, "evidenceId": "flex-obs-rearmed", "environmentDigest": "flex-env"},
            ),
            ("suggest", {"suggestion": {"operation": "local", "rearmed": True}}),
            ("approve", {"scope": "local", "rollback": {"action": "restore", "checkpoint": "flex-cp-rearmed"}}),
        ):
            code, result = api.dispatch(
                "POST", f"/api/v2/works/{w['work_id']}/execution-gate/{action}", body
            )
            assert code == 200, result
            w = result["work"]

    def gate_action(action, body):
        nonlocal w
        code, result = api.dispatch(
            "POST", f"/api/v2/works/{w['work_id']}/execution-gate/{action}", body
        )
        assert code == 200, result
        w = result["work"]
        return w

    settings["restart"] = restart
    settings["rearm"] = rearm_gate
    settings["gate"] = gate_action
    settings["api"] = lambda: api
    yield run, settings, jobs
    assert (
        git(repo, "branch", "--show-current") == "perf/flex"
        and git(repo, "rev-parse", "HEAD") == rev
    )
    assert target.read_text() == "keep my edits"
    store.close()


def test_submit_with_consent_and_export_only_verified_branch(lab):
    run, settings, jobs = lab
    run("prepare", 409, heads=16)
    w = run("prepare", heads=12)
    a = last(w, "dispatch")
    tree = Path(a["tree"])
    assert git(tree, "branch", "--show-current") == "fow/" + w["work_id"]
    with zipfile.ZipFile(Path(a["folder"]) / "payload/source.zip") as z:
        assert z.comment.decode() == w["base_revision"]
        assert b"dma_heads: 16" in z.read(CONFIG) and "tools/secret" not in z.namelist()
    run("submit", 409, confirmed="true")
    assert not jobs
    run("submit", confirmed=True)
    run("submit", 409, confirmed=True)
    assert len(jobs) == 1
    w = run("sync")
    assert w["status"] == "verifying"
    assert w["trials"][0]["result"]["pair"]["trial"]["speedup"] == 1.5
    run("export", 409, confirmed=True)
    w = run("prepare")
    assert last(w, "dispatch")["request"]["seed"] == 2402
    run("submit", confirmed=True)
    settings["repeat"] = True
    assert not run("sync", 409)["verification"]
    settings["repeat"] = False
    w = run("sync")
    assert w["status"] == "waiting_approval"
    run("export", 409, confirmed=True, candidateId="other")
    original = (tree / CONFIG).read_text()
    (tree / CONFIG).write_text("do not overwrite")
    run("export", 400, confirmed=True, candidateId=w["verification"]["candidateId"])
    (tree / CONFIG).write_text(original)
    settings["rearm"]()
    w = run("export", confirmed=True, candidateId=w["verification"]["candidateId"])
    assert w["status"] == "exported" and (tree / CONFIG).read_text().count(": 12") == 3
    assert git(tree, "diff", "--name-only") == CONFIG
    run("export", 409, confirmed=True, candidateId=w["verification"]["candidateId"])


def test_flex_submit_cannot_bypass_execution_gate(lab):
    run, settings, jobs = lab
    w = run("prepare", heads=12)
    settings["gate"]("block", {"reason": "manual hold"})
    api = settings["api"]()
    status, result = api.dispatch(
        "POST",
        f"/api/v2/works/{w['work_id']}/submit",
        {"version": api.store.get_work(w["work_id"])["version"], "confirmed": True},
    )
    assert status == 400 and "blocked" in result["error"]
    assert not jobs


def test_repack_only_unsent_legacy_job(lab, monkeypatch):
    run, _, jobs = lab
    with monkeypatch.context() as patch:
        patch.setattr(campaign, "job_name", lambda: "fow-flex-legacy")
        old = run("prepare", heads=12)
    before = last(old, "dispatch")
    run("submit", 409, confirmed=True)
    w = run("repack")
    after = last(w, "dispatch")
    assert after["name"].startswith("qihang-") and after["repackedFrom"] == before["name"]
    assert after["previousManifest"] == before["manifest"] != after["manifest"]
    assert after["request"] == dict(before["request"], name=after["name"])
    for key in ("trials_used", "candidates", "search_generation", "contract_digest"):
        assert w[key] == old[key]
    assert not jobs
    run("repack", 409)
    run("submit", confirmed=True)
    run("repack", 409)
    assert jobs == [after["name"]]


def test_uncertain_launch_reconciles_without_resubmission(lab):
    run, settings, jobs = lab
    w = run("prepare")
    settings["unknown"] = True
    w = run("submit", 400, confirmed=True)
    assert last(w, "dispatch")["state"] == "unknown"
    settings["restart"]()
    run("repack", 409)
    run("submit", 409, confirmed=True)
    run("prepare", 409)
    run("sync", 409)
    settings["regress"] = True
    w = run("sync", job=1)
    assert w["status"] == "no_winner" and len(jobs) == 1
    assert not w["verification"]


def test_payload_changes_block_submission(lab):
    run, _, jobs = lab
    w = run("prepare")
    a = last(w, "dispatch")
    root = Path(a["folder"])
    (root / "payload" / "request.json").write_text("{}")
    run("submit", 409, confirmed=True)
    assert jobs == []


def test_trial_failure_has_no_speedup(lab):
    run, settings, _ = lab
    run("prepare")
    run("submit", confirmed=True)
    settings["status"] = "FAILED"
    w = run("sync")
    assert w["status"] == "no_winner" and w["trials"][0]["failure_reason"] == "FAILED"
    assert w["trials"][0]["result"]["pair"] is None


def test_inconsistent_trace_and_wrong_contract(tmp_path):
    request = {"heads": {"base": 16, "candidate": 8}, "revision": "pinned", "seed": 0}
    measurements(tmp_path, request)
    with pytest.raises(StoreError):
        metrics.compare(tmp_path, request=dict(request, seed=1))
    path = tmp_path / "candidate-results.json"
    case = json.loads(path.read_bytes())
    case["results"][0]["timing"]["kernel_samples_ms"][0] = 7
    path.write_text(json.dumps(case))
    with pytest.raises(StoreError):
        metrics.compare(tmp_path, request=request)
    (tmp_path / "candidate-off.xplane.pb.gz").write_bytes(b"bad")
    with pytest.raises(StoreError):
        metrics.compare(tmp_path, request=request)


@pytest.mark.parametrize("lab", [{"budget": 2, "models": True}], indirect=True)
def test_flex_feedback_uses_previous_measurement_and_shortlists_best(lab, monkeypatch):
    from fow import providers

    run, settings, jobs = lab
    calls = []

    def propose(provider, model, prompt):
        calls.append(model)
        if model == "feedback":
            assert '"speedup":1.5' in prompt and '"heads":12' in prompt
        return json.dumps(
            {"candidates": [{"heads": 12 if model == "initial" else 8}]}
        ), providers.usage({})

    monkeypatch.setattr(providers, "request_api", propose)
    first = run("prepare")
    run("submit", confirmed=True)
    run("sync")
    second = run("prepare")
    assert last(second, "dispatch")["request"]["heads"]["candidate"] == 8
    settings["regress"] = True
    run("submit", confirmed=True)
    w = run("sync")
    assert last(w, "shortlist")["candidateId"] == first["candidates"][0]["candidate_id"]
    verify = run("prepare")
    assert last(verify, "dispatch")["request"]["heads"]["candidate"] == 12
    run("submit", confirmed=True)
    final = run("sync")
    assert final["status"] == "no_winner" and not final["verification"]
    assert len(jobs) == 3 and calls == ["initial", "feedback"]
    run("export", 409, confirmed=True, candidateId=first["candidates"][0]["candidate_id"])


@pytest.mark.parametrize("lab", [dict(roof=90)], indirect=True)
def test_fast_trial_below_roofline_does_not_advance(lab):
    run, _, _ = lab
    run("prepare")
    run("submit", confirmed=True)
    w = run("sync")
    assert w["trials"][0]["result"]["pair"]["trial"]["speedup"] == 1.5
    assert w["status"] == "no_winner" and not last(w, "shortlist")


@pytest.mark.parametrize("lab", [dict(roof=30)], indirect=True)
def test_repeat_must_qualify_again(lab, monkeypatch):
    run, _, _ = lab
    run("prepare")
    run("submit", confirmed=True)
    assert run("sync")["status"] == "verifying"
    real = campaign.compare

    def slower(*args, **kwargs):
        pair = real(*args, **kwargs)
        pair["trial"]["roofPct"] = 29.99
        return pair

    monkeypatch.setattr(campaign, "compare", slower)
    run("prepare")
    run("submit", confirmed=True)
    w = run("sync")
    assert w["status"] == "no_winner" and not w["verification"]


@pytest.mark.parametrize(
    "lab", [dict(choices={"initial": "q-minor@1"}, branch="experiment/heads")], indirect=True
)
def test_skill_version_drives_real_branch_and_survives_refresh(lab):
    run, settings, _ = lab
    w = run("prepare")
    a = last(w, "dispatch")
    assert a["request"]["heads"]["candidate"] == 8
    assert git(Path(a["tree"]), "branch", "--show-current") == "experiment/heads"
    assert [(r["stage"], r["node"]) for r in w["calls"]] == [
        ("contract", "contract@1"),
        ("initial", "q-minor@1"),
        ("static", "pack@1"),
    ]
    settings["restart"]()
    assert run("prepare", 409)["calls"] == w["calls"]


def test_failed_static_gate_blocks_submit(lab, monkeypatch):
    run, _, jobs = lab
    run("prepare")
    monkeypatch.setattr(
        campaign,
        "lower",
        lambda folder, heads: [dict(heads=n, lse=False, ok=n == 16) for n in heads],
    )
    run("lower", heads=[12])
    run("submit", 409, confirmed=True)
    assert not jobs
