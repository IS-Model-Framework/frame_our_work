from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "prepare_fow_aot_env.sh"


def test_aot_bundle_gate_checks_jax_jaxlib_and_libtpu_wheels():
    source = SCRIPT.read_text(encoding="utf-8")

    assert "grep -Eq '^wheels-new/jax-0\\.11\\.2(-[^/]*)?\\.whl$'" in source
    assert "grep -Eq '^wheels-new/jaxlib-[^/]+\\.whl$'" in source
    assert "grep -Eq '^wheels-new/libtpu-[^/]+\\.whl$'" in source
    assert 'fail "$bundle lacks a JAX 0.11.2 wheel"' in source
    assert 'fail "$bundle lacks a jaxlib wheel"' in source
    assert 'fail "$bundle lacks a libtpu wheel"' in source
