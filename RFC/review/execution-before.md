# FOW v2 strict review evidence

- Fixed source snapshot: `%TEMP%\frame-our-work-review-20261227-121121398`
- Scope: `fow_v2`, `web_v2`, `fow_v2_app.py`, `tests_v2`; no v1 review.
- All temporary SQLite databases and harness roots were created under `%TEMP%`; no workspace file was edited by this review.
- Snapshot test run: `python -m pytest -q tests_v2` -> `5 passed in 0.72s`.

## Behavior reproductions

### Goal / target / hardware

- Requested `target_ratio=0.5` produced a 5.0 ms target from a 10.0 ms baseline.
- Independent verification returned 7.83 ms and still moved the work to `waiting_approval`; `target_satisfied=false`.
- Frozen target `outside/target.py` was accepted while repository `allowedPaths` was only `kernels/allowed.py`.
- Requested hardware `tpu-v6e-1` was reported as `ready`, but doctor evidence reported `jax=not-run-local-simulator` and `pallas=not-run-local-simulator`.
- Invalid `target_ratio=1.5` was accepted.

### Approval / identity

- Candidate owned by work 1 was approved and applied to work 2; work 2 completed and promoted work 1's candidate digest.
- Approval with `approved_by=""` and apply with arbitrary `applied_by="attacker"` succeeded.
- Approval expired at `2000-01-01T00:00:00+00:00` still applied successfully.
- A measured candidate different from `verify_best`'s best candidate applied successfully.
- Empty `created_by` was accepted; HTTP dispatch has no principal/session/auth input.

### Experience / recovery

- A verified experience from a `cpu` work was admitted as an `experience_candidate` for a `tpu-v6e-1` work with no compatibility gate.
- Direct store promotion with candidate id `does-not-exist` created a `verified` experience.
- A worker exception left work `searching`, two trials `queued` after two retries, and zero failure evidence; no recovery API exists.
- Apply failure after entering `applying` left the work `applying`; `apply_unknown` was never set.

### Real harness / apply

- `LocalPallasHarness` could not pass `FowRuntime.doctor`: `KeyError: 'baseline'`, leaving work `doctoring`.
- Direct local benchmark returned `benchmark-ok`, but receipt invariants only had `benchmark=true, contract=true`; compile/correctness argv were not invoked.
- Default app/runtime path is `SimulatedPallasHarness`; no model selection or real TPU invocation exists in the reviewed files.
- Apply returned `applyMode=experience-promotion-local-v1`, marked work `completed`, and left the target file content `before\n` unchanged.

### Extra integrity checks

- A forged receipt with wrong contract/candidate digests, attacker profile/signer, and `trusted=false` still measured and verified successfully because only invariant booleans are checked.
- Re-registering the same repository binding after freeze changed doctor revision from `rev-A` contract base to `rev-B` runtime evidence.
- `freeze_contract(max_trials=1)` stored budget 1 but proposal admitted 3 candidates because proposal uses the work row's default max_trials 8.
