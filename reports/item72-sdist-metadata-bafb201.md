# Item 72 sdist metadata evidence

Date: 2027-01-02 (Windows PowerShell)

## Scope

- PR23 branch: `fix/single-version-source-5498056`
- Source head under test: `bafb201d034044dcb8ff473b8780a3069f1bb783`
- Source tree: `5917dab3a62895cf8b85534a7c689c54a694aade`
- Canonical source: `fow.version.APP_VERSION = 0.13.4`

## Commands and exit codes

1. `python -m build --sdist --outdir artifacts/item72-sdist-bafb201-root-failure` from the repository root  
   Exit `1`: `No module named build.__main__; 'build' is a package and cannot be directly executed`.
2. `python -m venv artifacts/item72-sdist-bafb201/build-venv`  
   Exit `0`.
3. `artifacts/item72-sdist-bafb201/build-venv/Scripts/python.exe -m pip install --disable-pip-version-check build`  
   Exit `0`; installed `build 1.6.1` only in the isolated build venv.
4. From `%TEMP%`, `artifacts/item72-sdist-bafb201/build-venv/Scripts/python.exe -m build --sdist --outdir artifacts/item72-sdist-bafb201 C:\Users\qihang\orca\workspaces\frame_our_work\crayfish`  
   Exit `0`; generated the sdist below. Running outside the repository avoids the root `build/` directory shadowing the installed build module.
5. `python scripts/verify_sdist_install.py artifacts/item72-sdist-bafb201/frame_our_work-0.13.4.tar.gz`  
   Exit `0`; the script created a new temporary venv, installed the sdist, and probed from a temporary `outside-source` directory.

The reproducible verifier is `scripts/verify_sdist_install.py`. Its probe runs only in the fresh venv and executes `importlib.metadata.version("frame-our-work")` plus `from fow.version import APP_VERSION`; it asserts equality and prints the installed module path.

## Artifact and installed metadata

- Sdist: `C:\Users\qihang\orca\workspaces\frame_our_work\crayfish\artifacts\item72-sdist-bafb201\frame_our_work-0.13.4.tar.gz`
- Size: `613637` bytes
- SHA-256: `4e2de5458f537e04448cbccd4e4643046488a8f5ef10a432b3cfb58ea53ed0a3`
- Probe output: `metadata=0.13.4 app_version=0.13.4 module=C:\Users\qihang\AppData\Local\Temp\fow-sdist-install-ujxsfjwu\venv\Lib\site-packages\fow\__init__.py`
- Result: installed `importlib.metadata.version("frame-our-work") == "0.13.4" == installed `fow.version.APP_VERSION`

No installer, release, merge, or unrelated test run was performed.
