# Item 72 wheel metadata evidence

Date: 2027-01-02 (Windows PowerShell)

## Scope

- PR23 branch: `fix/single-version-source-5498056`
- Baseline and source under test: `f57b68ed6ac8110222fae47b9c56517d1f33757e`
- Source tree: `c397712d04dd00864ef413d8fe146a91ba129604`
- Canonical source: `fow.version.APP_VERSION = 0.13.4`

## Commands and exit codes

1. `python -m build --wheel --sdist --outdir artifacts/item72-wheel-metadata-f57b68e`  
   Exit `1`: `No module named build.__main__; 'build' is a package and cannot be directly executed`.
2. `python -m venv artifacts/item72-wheel-metadata-f57b68e/venv`  
   Exit `0`; this is the isolated build environment.
3. `artifacts/item72-wheel-metadata-f57b68e/venv/Scripts/python.exe -m pip wheel . --no-deps --wheel-dir artifacts/item72-wheel-metadata-f57b68e/dist`  
   Exit `0`; generated the wheel below.
4. `artifacts/item72-wheel-metadata-f57b68e/venv/Scripts/python.exe scripts/verify_distribution_metadata.py artifacts/item72-wheel-metadata-f57b68e/dist`  
   Exit `0`; output: `frame_our_work-0.13.4-py3-none-any.whl: metadata=0.13.4 expected=0.13.4`.

The reproducible verifier is `scripts/verify_distribution_metadata.py`. It installs each wheel or sdist into a temporary target with `pip --no-deps --no-index --no-build-isolation`, then reads `importlib.metadata.version("frame-our-work")` and asserts equality with `fow.version.APP_VERSION`.

## Artifact

- Wheel: `C:\Users\qihang\orca\workspaces\frame_our_work\crayfish\artifacts\item72-wheel-metadata-f57b68e\dist\frame_our_work-0.13.4-py3-none-any.whl`
- Size: `494366` bytes
- SHA-256: `71902918d8456bd85b6ab1a670e74be25daca38b85ca31636e5d1fa47c087252`
- Metadata evidence: `importlib.metadata.version("frame-our-work") == "0.13.4" == fow.version.APP_VERSION`

## Gap

The approved environment has no runnable `build` module, so the combined `python -m build` wheel/sdist command failed before building and no sdist was generated. The isolated `pip wheel .` fallback validated the generated wheel; no unrelated tests, merge, release, or publish action was performed.
