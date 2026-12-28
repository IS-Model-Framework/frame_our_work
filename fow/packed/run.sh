#!/usr/bin/env bash
set -euo pipefail
work=$(realpath "$1")
out=$(realpath "$2")
mode=${3:-measure}
scratch=$(mktemp -d /tmp/fow-flex.XXXXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
cd "$work"
sha256sum --strict --quiet -c TRANSPORT.sha256
bundle=$(realpath "${FLEX_ENV_BUNDLE:?missing FLEX_ENV_BUNDLE}")
mkdir -p "$scratch/env" "$scratch/python"
tar -xf "$bundle" -C "$scratch/env"
tar -xzf "$scratch/env/python312.tar.gz" -C "$scratch/python"
export OPENBLAS_NUM_THREADS=4 OMP_NUM_THREADS=4 JAX_ENABLE_COMPILATION_CACHE=false
unset PYTHONPATH PYTHONHOME XLA_FLAGS TPU_LIBRARY_PATH JAX_DEFAULT_MATMUL_PRECISION JAX_ENABLE_X64
export TPU_SKIP_MDS_QUERY=1 TPU_WORKER_HOSTNAMES=localhost TPU_ACCELERATOR_TYPE=v6e-1
"$scratch/python/bin/python3.12" -I -m venv "$scratch/venv"
py="$scratch/venv/bin/python"
"$py" -I -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir "$scratch/env/wheels-new/"*.whl
"$py" -I -m pip check
cd "$scratch"
failed=0
for variant in base candidate; do
  echo "BEGIN $variant $(date -u)"
  dump="$scratch/dump-$variant"
  mkdir -p "$dump"
  export LIBTPU_INIT_ARGS="--xla_tpu_scoped_vmem_limit_kib=98304 --xla_jf_dump_to=$dump --xla_jf_dump_llo_text=true --xla_jf_dump_llo_pass_label_regex=^(final_bundles|final_hlo-static-per-bundle-utilization)$"
  "$py" -IBu "$work/runner.py" "$mode" "$out" "$variant" "$dump" || { echo "FAILED $variant"; if [[ "$variant" == base ]]; then exit 1; fi; failed=1; }
done
exit "$failed"
