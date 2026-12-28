"""Packed16 remote worker adapted from the Flex Job 1605 runner. TPU environment only."""

import gzip
import hashlib
import importlib
import json
import sys
import tempfile
import zipfile
from importlib.metadata import version
from pathlib import Path

import numpy as np

work = Path(__file__).resolve().parent
mode = sys.argv[1]
out = Path(sys.argv[2]).resolve()
case = sys.argv[3]
dump = Path(sys.argv[4]).resolve()
out.mkdir(parents=True, exist_ok=True)
dump.mkdir(parents=True, exist_ok=True)

request = json.loads((work / "request.json").read_text())
heads_per_group = request["heads"][case]
source_sha = request["revision"]


def hashit(data):
    return hashlib.sha256(data).hexdigest()


info = {
    "case": case,
    "source": source_sha,
    "request": hashit((work / "request.json").read_bytes()),
    "dtype": "bfloat16",
    "causal": True,
    "contiguous_segments": True,
    "return_lse": False,
    "tiling": dict(
        dma_heads=heads_per_group,
        q_dma_tile=512,
        kv_dma_tile=512,
        q_compute_tile=512,
        kv_compute_tile=512,
        q_compute_heads=heads_per_group,
        kv_compute_heads=heads_per_group,
    ),
    "shape": {
        "batch": 1,
        "num_q_heads": 96,
        "num_kv_heads": 96,
        "q_seq_len": 8192,
        "kv_seq_len": 8192,
        "head_dim": 128,
    },
    "results": [],
}
result_path = out / f"{case}-results.json"
stage = "setup"


def save():
    result_path.write_text(json.dumps(info, indent=1), encoding="utf-8")


def record_failure(stage, exc):
    info["failed_stage"] = stage
    info["error_type"] = type(exc).__name__
    info["error"] = repr(exc)
    save()
    print(f"FAILED {case} stage={stage} {type(exc).__name__}: {exc}", flush=True)


try:
    tmp = tempfile.TemporaryDirectory()
    src = Path(tmp.name)
    with zipfile.ZipFile(work / "source.zip") as z:
        assert z.comment.decode() == source_sha
        z.extractall(src)
    kernel = src / "pallas_kernels/kernels/flex_attention.py"
    sys.path[:0] = [str(src), str(work)]
    import jax
    from benchmarks import bench_flex_attention as b
    from trace_reader import inspect_xspace

    module = importlib.import_module("pallas_kernels.kernels.flex_attention")
    assert Path(module.__file__) == kernel
    info["jax"] = jax.__version__
    info["jaxlib"] = version("jaxlib")
    info["libtpu"] = version("libtpu") if mode == "measure" else None
    info["device"] = jax.local_devices()[0].device_kind
    assert info["device"] == "TPU v6 lite" and jax.__version__ == "0.11.2"
    save()

    cfg = b.load_kernel_config(
        "flex_attention",
        config_dir=src / "pallas_kernels/configs",
        overrides={"tiling": {"packed": info["tiling"]}, "params": {"contiguous_segments": True}},
    )
    assert cfg.shape == info["shape"] and cfg.dtype == info["dtype"]
    runner = b.get_kernel("flex_attention", cfg)
    tiles = runner.block_sizes(packed=True)
    info["q_minor"] = b._use_q_minor(tiles, heads_per_group, heads_per_group)
    stage = "schedule"
    samples = json.loads((work / "segments.json").read_text(encoding="utf-8"))
    assert list(samples) == list(b.PACKED16)
    samples.update(align_512=[512] * 16, align_1024=[1024] * 8)
    schedules = []
    for name, lengths in samples.items():
        xx = b.segment_array([lengths])
        sch = jax.block_until_ready(b.make_schedule(xx, 1, tiles))
        schedules.append(sch)
        metrics = b.schedule_metrics([lengths], sch, tiles, 96, 128, q_minor=info["q_minor"])
        info["results"].append({"name": name, "lengths": lengths, "metrics": metrics})
    save()
    print(f"SCHEDULE_OK {case} {len(info['results'])}", flush=True)

    def invoke(q, k, v, schedule, return_lse=False):
        kwargs = dict(
            segment_ids=None,
            causal=True,
            sm_scale=128**-0.5,
            block_sizes=tiles,
            schedule=schedule,
            contiguous_segments=True,
            return_lse=return_lse,
            interpret_mode=False,
            dma_heads=heads_per_group,
            compute_heads=heads_per_group,
        )
        return module.flex_attention(q, k, v, **kwargs)

    @jax.jit
    def fwd(q, k, v, schedule):
        return invoke(q, k, v, schedule, return_lse=False)

    @jax.jit
    def fwd_lse(q, k, v, schedule):
        return invoke(q, k, v, schedule, return_lse=True)

    # The first compilation is also the AOT gate for this candidate. It happens
    # before any timing and is archived with the same dump directory.
    (qkv,) = runner.make_inputs(jax.random.key(request["seed"]))
    qkv = tuple(jax.block_until_ready(x) for x in qkv)
    info["input_hashes"] = [hashit(np.asarray(x).view(np.uint16).tobytes()) for x in qkv]
    args0 = (*qkv, schedules[0])
    stage = "aot_off"
    print(f"AOT_BEGIN {case}", flush=True)
    before = set(dump.rglob("*"))
    exe = fwd.lower(*args0).compile()
    hlo = exe.as_text()
    assert "flex_attention_fwd" in hlo or "flex_attention_fwd_kv_wave" in hlo
    files = [
        p
        for p in dump.rglob("*")
        if p not in before
        and p.is_file()
        and (
            p.name.endswith("-final_bundles.txt")
            or p.name.endswith("-final_hlo-static-per-bundle-utilization.txt")
        )
    ]
    with zipfile.ZipFile(
        out / f"{case}-off-program.zip", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1
    ) as z:
        z.writestr("compiled.hlo", hlo)
        for p in files:
            z.write(p, p.name)
    info["aot_off"] = {
        "files": [p.name for p in files],
        "program_text_sha256": hashit(hlo.encode()),
    }
    print(f"AOT_OK {case} off files={len(files)}", flush=True)
    stage = "aot_on"

    before = set(dump.rglob("*"))
    exe_lse = fwd_lse.lower(*args0).compile()
    hlo_lse = exe_lse.as_text()
    assert "flex_attention_fwd" in hlo_lse or "flex_attention_fwd_kv_wave" in hlo_lse
    files_lse = [
        p
        for p in dump.rglob("*")
        if p not in before
        and p.is_file()
        and (
            p.name.endswith("-final_bundles.txt")
            or p.name.endswith("-final_hlo-static-per-bundle-utilization.txt")
        )
    ]
    with zipfile.ZipFile(
        out / f"{case}-on-program.zip", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1
    ) as z:
        z.writestr("compiled.hlo", hlo_lse)
        for p in files_lse:
            z.write(p, p.name)
    info["aot_on"] = {
        "files": [p.name for p in files_lse],
        "program_text_sha256": hashit(hlo_lse.encode()),
    }
    print(f"AOT_OK {case} on files={len(files_lse)}", flush=True)
    save()

    tol = cfg.get_tolerance("bfloat16")
    info["tolerance"] = tol

    def check_lse(output, lengths, qkv):
        got = np.asarray(output)
        edges = np.cumsum([0, *lengths])
        ix = np.unique(
            np.r_[
                edges[:-1],
                edges[1:] - 1,
                np.arange(0, 8192, 512),
                511,
                1023,
                2047,
                4095,
                6656,
                6688,
                6689,
                6911,
                6912,
            ]
        )
        starts = np.repeat(edges[:-1], lengths)[ix]
        cols = np.arange(8192)
        mask = (cols >= starts[:, None]) & (cols <= ix[:, None])
        maxerr = 0.0
        for h in (0, 47, 95):
            qh, kh = (np.asarray(x)[0, h].astype(np.float32) for x in qkv[:2])
            z = np.where(mask, (qh[ix] @ kh.T) * np.float32(128**-0.5), -np.inf)
            mx = z.max(axis=1)
            ref = mx + np.log(np.exp(z - mx[:, None]).sum(axis=1))
            maxerr = max(maxerr, float(np.max(np.abs(got[0, h, ix] - ref))))
        return maxerr

    stage = "correctness"
    gate_errors = []
    for i, (name, lengths) in enumerate(samples.items()):
        args = (*qkv, schedules[i])
        off = np.asarray(jax.block_until_ready(fwd(*args)))
        out_lse, lse = jax.block_until_ready(fwd_lse(*args))
        out_lse = np.asarray(out_lse)
        lse = np.asarray(lse)
        assert np.isfinite(off).all() and np.isfinite(out_lse).all()
        b.check_output(qkv, off, [lengths], cfg)
        b.check_output(qkv, out_lse, [lengths], cfg)
        lse_err = check_lse(lse, lengths, qkv)
        if not np.isfinite(lse).all() or lse_err > 0.08:
            raise AssertionError((name, "lse", lse_err))
        gate_errors.append({"name": name, "lse_max_abs": lse_err})
        info["results"][i]["gate"] = gate_errors[-1]
        save()
        print(f"GATE_OK {case} {name} lse={lse_err:.6g}", flush=True)
    info["gates_passed"] = True
    save()

    stage = "host"

    def host_samples(fn, args, repeats=20):
        for _ in range(5):
            jax.block_until_ready(fn(*args))
        return b.measure(fn, *args, repeats=repeats)

    for i, (name, lengths) in enumerate(samples.items()):
        args = (*qkv, schedules[i])
        host = host_samples(fwd, args)
        info["results"][i]["timing"] = b.timing_metrics(host, info["results"][i]["metrics"], 918, 1)
        print(f"TIMED_HOST {case} {name} {info['results'][i]['timing']['median_ms']}", flush=True)
    save()

    stage = "xprof"
    profile_calls = 10
    profile_options = jax.profiler.ProfileOptions()
    profile_options.python_tracer_level = 0
    profile_options.enable_hlo_proto = True
    profile_options.raise_error_on_start_failure = True
    with tempfile.TemporaryDirectory() as directory:
        try:
            with jax.profiler.trace(directory, profiler_options=profile_options):
                step = 0
                for i, (name, lengths) in enumerate(samples.items()):
                    args = (*qkv, schedules[i])
                    for _ in range(profile_calls):
                        with jax.profiler.StepTraceAnnotation("flex_benchmark", step_num=step):
                            jax.block_until_ready(fwd(*args))
                        step += 1
            xplanes = list(Path(directory).rglob("*.xplane.pb"))
            if len(xplanes) != 1:
                raise RuntimeError(f"expected one xplane, got {xplanes}")
            raw = xplanes[0].read_bytes()
            plane_path = out / f"{case}-off.xplane.pb.gz"
            plane_path.write_bytes(gzip.compress(raw, compresslevel=2))
            parsed = inspect_xspace(raw)[0]
            events = [
                e
                for e in parsed["forward"]
                if e["line"] == "XLA Ops" and e["name"].lstrip("%").startswith("flex_attention_fwd")
            ]
            expected = len(samples) * profile_calls
            if len(events) != expected:
                raise RuntimeError(f"expected {expected} flex events, got {len(events)}")
            info["xprof"] = {
                "file": plane_path.name,
                "sha256": hashit(plane_path.read_bytes()),
                "events": len(events),
            }
            for i, (name, _) in enumerate(samples.items()):
                stamps = [
                    e["duration_ps"] / 1e9
                    for e in events[i * profile_calls : (i + 1) * profile_calls]
                ]
                info["results"][i]["timing"]["kernel_samples_ms"] = stamps
                info["results"][i]["timing"]["kernel_p50_ms"] = float(np.median(stamps))
                info["results"][i]["timing"]["kernel_p95_ms"] = float(np.percentile(stamps, 95))
        except Exception as exc:
            info["xprof_error"] = repr(exc)
            raise
    info["complete"] = True
    save()
    print(f"COMPLETE {case}", flush=True)
except Exception as exc:
    record_failure(stage, exc)
    raise
