# LLOscope consumer integration

FOW consumes the generic workflow projection emitted by lloscope. The existing
FOW extension points are the SQLite `trials` row returned by `FowStore.get_run`,
the `/api/v2/runs/{runId}` route in `fow/api/http.py`, and the run list emitted
by `fow.workflow.artifact` for the Product path.

## Handshake

1. The producer sends a JSON receipt to
   `POST /api/v2/runs/{runId}/consumer-receipt`.
2. The envelope contains `contract`, `receipt`, `manifest`, `artifactIndex`,
   `logs`, and `nextAction`. The contract schema is
   `fow.consumer.workflow.v1`; the receipt schema is
   `fow.consumer.receipt.v1`.
3. FOW checks only generic identity and shape: contract `workId`, receipt
   `runId`, a non-empty receipt status, a reason for `blocked`, and artifact
   links with a name/path plus URI/url/path. The `environment`, `nodes`,
   `workload`, toolchain, lowering, and evidence fields remain opaque consumer
   data.
4. FOW stores the contract on the work, stores the full receipt projection on
   the trial, indexes each artifact link in `run_artifacts`, and appends a
   `consumer_receipt` run event. Repeating the same `receiptId` is idempotent.
5. Run GET responses expose `consumerContract`, `blockedReason`, `logs`,
   `artifactLinks`, and `nextAction`. Product results expose the same fields
   under each run. Artifact content remains subject to the existing FOW
   sharing rules.

## Compatibility assumptions

- FOW owns run/work identity, repository binding, DAG ownership, attempt
  fencing, approvals, persistence, and transport.
- LLOscope owns profile-specific environment, version matrix, lowering
  sequence, test selection, manifest semantics, and evidence interpretation.
- A `target_runtime_unavailable` blocked receipt is evidence that execution was
  not completed. FOW never converts a manifest, JUnit report, or local replay
  into target success; target success requires explicit target evidence from
  the consumer.
- Paths and credentials are consumer-owned profile data. FOW does not add
  lloscope defaults, resolve host paths, or accept credentials in the generic
  contract.
- The checked-in receipt fixture is a local integration artifact. It exercises
  the contract from lloscope commit `770f164` without importing JAX, libtpu, or
  a remote service; it does not claim target execution.
