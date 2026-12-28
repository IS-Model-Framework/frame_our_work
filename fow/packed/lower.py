"""Offline Pallas lowering. No device timings or correctness claims."""

import hashlib
import importlib
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path


def screen(payload, heads):
    os.environ.update(JAX_PLATFORMS="cpu", JAX_ENABLE_COMPILATION_CACHE="false")
    import jax
    from jax.sharding import AbstractDevice, AbstractMesh, use_abstract_mesh

    if jax.__version__ != "0.11.2":
        raise ValueError("JAX 0.11.2 required")
    request = json.loads((payload / "request.json").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(payload / "source.zip") as z:
            if z.comment.decode() != request["revision"]:
                raise ValueError("revision mismatch")
            z.extractall(tmp)
        sys.path.insert(0, tmp)
        from benchmarks import bench_flex_attention as b
        from pallas_kernels.kernels.flash_attention import BlockSizes

        m = importlib.import_module("pallas_kernels.kernels.flex_attention")
        tiles = BlockSizes(block_b=1, block_q=512, block_k_major=512, block_k=512)
        samples = json.loads((payload / "segments.json").read_bytes())
        sch = jax.block_until_ready(
            b.make_schedule(b.segment_array([next(iter(samples.values()))]), 1, tiles)
        )
        q = jax.ShapeDtypeStruct((1, 96, 8192, 128), jax.numpy.bfloat16)
        mesh = AbstractMesh((1,), ("x",), abstract_device=AbstractDevice("TPU v6 lite", 1, "tpu"))
        for n in heads:
            for lse in (False, True):

                def f(q, k, v, s, n=n, lse=lse):
                    return m.flex_attention(
                        q,
                        k,
                        v,
                        causal=True,
                        sm_scale=128**-0.5,
                        block_sizes=tiles,
                        schedule=s,
                        contiguous_segments=True,
                        return_lse=lse,
                        interpret_mode=False,
                        dma_heads=n,
                        compute_heads=n,
                    )

                row = dict(
                    heads=n, lse=lse, jax=jax.__version__, qMinor=b._use_q_minor(tiles, n, n)
                )
                try:
                    with use_abstract_mesh(mesh):
                        ir = (
                            jax.jit(f)
                            .trace(q, q, q, sch)
                            .lower(lowering_platforms=("tpu",))
                            .as_text()
                            .encode()
                        )
                    row.update(ok=True, bytes=len(ir), sha256=hashlib.sha256(ir).hexdigest())
                except Exception as exc:
                    row.update(ok=False, error=str(exc)[:300])
                print(json.dumps(row), flush=True)


if __name__ == "__main__":
    screen(Path(sys.argv[1]), list(map(int, sys.argv[2:])))
