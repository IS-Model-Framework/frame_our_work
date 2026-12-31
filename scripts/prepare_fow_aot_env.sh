#!/usr/bin/env bash
set -euo pipefail

# Check or bootstrap the three environments used by the FOW Flex AOT path.
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
cd "$ROOT"

usage() {
    cat <<'EOF'
Usage: scripts/prepare_fow_aot_env.sh [--check|--bootstrap]

Environment overrides:
  FOW_PYTHON          Hub/bootstrap Python (default: python3)
  FOW_SKY_PYTHON      Python containing the operator's SkyPilot install
  FOW_LOWER_PYTHON   Python for offline TPU lowering (default: FOW_PYTHON)
  FOW_FLEX_BUNDLE    Shared-pool /models/*.tar environment bundle
  FOW_PALLAS_REPO    PallasKernels checkout (default: ~/projects/PallasKernels)
  FOW_RUN_ROOT       FOW run root (default: ~/FrameOurWork/runs)
  FOW_FLEX_DOCS      Flex evidence checkout (default: ~/projects/flex-attention-tuning)
  FOW_VENV           Bootstrap venv (default: .venv-fow-aot)

--check validates paths and installed metadata without changing the system.
--bootstrap creates FOW_VENV and installs this repository's test extra, then
performs the same checks. TPU execution remains a separate SkyPilot action.
EOF
}

mode="${1:---check}"
case "$mode" in
    --check|--bootstrap) ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

py="${FOW_PYTHON:-python3}"
lower_py="${FOW_LOWER_PYTHON:-$py}"
sky_py="${FOW_SKY_PYTHON:-}"
bundle="${FOW_FLEX_BUNDLE:-}"
pallas_repo="${FOW_PALLAS_REPO:-$HOME/projects/PallasKernels}"
run_root="${FOW_RUN_ROOT:-$HOME/FrameOurWork/runs}"
flex_docs="${FOW_FLEX_DOCS:-$HOME/projects/flex-attention-tuning}"
venv="${FOW_VENV:-$ROOT/.venv-fow-aot}"

fail() { echo "ERROR: $*" >&2; exit 2; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || fail "missing command: $1"; }
need_file() { [ -f "$1" ] || fail "missing file: $1"; }
need_dir() { [ -d "$1" ] || fail "missing directory: $1"; }

need_cmd git
need_cmd tar
need_cmd sha256sum
need_cmd "$py"

if [ "$mode" = "--bootstrap" ]; then
    "$py" -m venv "$venv"
    # The Hub uses the repository package; TPU wheels belong in FLEX_ENV_BUNDLE.
    "$venv/bin/python" -m pip install -e ".[test]"
    py="$venv/bin/python"
fi

"$py" - <<'PY'
import sys

if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11 or newer is required")
print(f"hub_python={sys.executable} {sys.version.split()[0]}")
PY

need_dir "$pallas_repo"
revision="$(git -C "$pallas_repo" rev-parse --verify 9779d7de0cafdf773078479beb46c9e6aba8f179^{commit} 2>/dev/null || true)"
[ "$revision" = "9779d7de0cafdf773078479beb46c9e6aba8f179" ] || \
    fail "PallasKernels must contain revision 9779d7de0cafdf773078479beb46c9e6aba8f179"
echo "pallas_repo=$pallas_repo revision=$revision"

need_dir "$run_root"
echo "run_root=$run_root"
if [ -d "$flex_docs" ]; then
    echo "flex_docs=$flex_docs"
else
    echo "flex_docs=$flex_docs (optional evidence checkout not present)"
fi

if [ -n "$sky_py" ]; then
    need_file "$sky_py"
    "$sky_py" - <<'PY'
import importlib.metadata
import importlib.util
import sys

if importlib.util.find_spec("sky") is None:
    raise SystemExit("FOW_SKY_PYTHON does not provide the sky module")
if importlib.util.find_spec("requests") is None:
    raise SystemExit("FOW_SKY_PYTHON does not provide requests")
try:
    version = importlib.metadata.version("skypilot")
except importlib.metadata.PackageNotFoundError:
    version = "unknown"
print(f"operator_python={sys.executable} skypilot={version}")
PY
else
    echo "operator_python=unset (set FOW_SKY_PYTHON to the SkyPilot environment)"
fi

need_cmd "$lower_py"
"$lower_py" - <<'PY'
import os
import sys

os.environ["JAX_PLATFORMS"] = "cpu"
try:
    import jax
except Exception as exc:
    raise SystemExit(f"offline lowering import failed: {type(exc).__name__}: {exc}")
if jax.__version__ != "0.11.2":
    raise SystemExit(f"offline lowering requires JAX 0.11.2, found {jax.__version__}")
print(f"lower_python={sys.executable} jax={jax.__version__} platform={jax.default_backend()}")
PY

[ -n "$bundle" ] || fail "set FOW_FLEX_BUNDLE to the shared-pool /models/*.tar bundle"
case "$bundle" in
    /models/*.tar) ;;
    *) fail "FOW_FLEX_BUNDLE must match /models/*.tar" ;;
esac
need_file "$bundle"
tar -tf "$bundle" >/dev/null
tar -tf "$bundle" | grep -Fx 'python312.tar.gz' >/dev/null || fail "$bundle lacks python312.tar.gz"
tar -tf "$bundle" | grep -Eq '^wheels-new/[^/]+\.whl$' || fail "$bundle lacks wheels-new/*.whl"
tar -tf "$bundle" | grep -Eq '^wheels-new/jax-0\.11\.2(-[^/]*)?\.whl$' || \
    fail "$bundle lacks a JAX 0.11.2 wheel"
tar -tf "$bundle" | grep -Eq '^wheels-new/jaxlib-[^/]+\.whl$' || \
    fail "$bundle lacks a jaxlib wheel"
tar -tf "$bundle" | grep -Eq '^wheels-new/libtpu-[^/]+\.whl$' || \
    fail "$bundle lacks a libtpu wheel"
echo "flex_bundle=$bundle"
echo "worker_contract=python3.12 + JAX 0.11.2 + jaxlib/libtpu wheels + TPU v6 lite"
echo "operator_contract=SkyPilot pool shared-v6e, accelerator tpu-v6e-1, num_nodes=1"
