# RFC 0019 · 跨模型交接与受控 thinking effort

2026-12-27 · FOW provider/runtime contract

## Status

Implemented for local stage routes in 0.10.0. The full handoff is derived from the frozen ledger; the automatic proposal transport passes a reduced view.

## Goals and non-goals

Goals:

- Select an independent provider/source and model per stage without coupling to one vendor.
- Pass an optional model-specific thinking/reasoning effort only when the provider catalog explicitly declares it.
- Keep handoffs useful for a next stage while excluding credentials, raw hidden reasoning, and unbounded transcripts.
- Preserve old `{id, model}` routes and make unsupported settings fail before transport.

Non-goals:

- Inferring support from a model name, provider brand, or a successful request.
- Normalizing vendor-specific hidden reasoning into the handoff.
- Treating model claims as execution evidence.

## Route interface

A stage route is:

```json
{"id":"cc:codex:local","model":"gpt-5.4","effort":"high"}
```

`effort` is optional. The old form `{"id":"…","model":"…"}` remains valid and sends no effort override. A route is rejected if its `id` is not in the current catalog, its model is not listed by that source, or `effort` is not declared for that model.

`GET /api/v2/models` returns provider entries with this shape (secrets and API keys are never returned):

```json
{
  "id":"cc:codex:local",
  "label":"codex · Local",
  "wire":"responses",
  "models":["gpt-5.4"],
  "efforts":[],
  "effortsByModel":{"gpt-5.4":["none","low","medium","high","xhigh"]}
}
```

`efforts` is always a list of strings and is empty when no source-level claim is available. `effortsByModel` is optional; callers use `effortsByModel[model]` when present, otherwise `efforts`. Empty means “not available/verified”, not “all values accepted”.

Manual providers may declare `efforts` at registration. Codex discovery reads `supported_reasoning_levels[*].effort` from the local models cache. CC Switch model catalogs accept the same declaration when present; absent metadata stays empty.

## Wire behavior

- Responses: `effort` is sent as `{"reasoning":{"effort":"…"}}`.
- Codex CLI: `effort` is sent as `-c model_reasoning_effort=…`; the local catalog is the authority for supported values.
- Chat Completions, Anthropic Messages, and Gemini: the current implementation does not claim a common `effort` wire. An explicit effort is rejected rather than silently dropped or translated.
- No fallback to another model, source, wire, or effort occurs after rejection or transport failure.

Vendor values are model-dependent. OpenAI’s reasoning guide lists model-dependent values such as `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`; its model pages differ (for example GPT-5 and GPT-5.2 advertise different sets). Codex’s model cache exposes `supported_reasoning_levels` with an `effort` field. Therefore catalog declarations, not hard-coded universal values, are required.

## Handoff contract

The workflow owner provides a versioned stage context. The provider layer may pass a bounded task packet containing:

- schema/version and next stage;
- objective, base revision, stage constraints, and selected skill metadata;
- remaining budget;
- bounded attempts, failures, measurements, and machine reports;
- at most the last three bounded advisor notes (each truncated by the workflow contract).

The packet must not contain API keys, bearer tokens, local credential paths, private account identifiers, raw model traces, hidden chain-of-thought, or unrestricted prompts. Evidence is factual and machine-produced; a model’s proposed result is not a measurement. The automatic proposal omits contract digest, base revision, raw evidence IDs and local paths. It retains structured gate outcomes, measurements, and the configuration/result history including failures. Review objective and skill text before authorizing a provider: user-supplied text is not a secret scanner.

Cross-model handoff is a structured transfer, not a transcript replay. The receiving model must treat it as untrusted task data and return only the stage’s bounded output contract. The workflow layer remains responsible for versioned attached stage context and evidence verification.

## Research basis

- OpenAI Agents SDK documents typed handoff input and input filters, supporting a validated, intentionally filtered handoff rather than forwarding an entire conversation: [Python handoffs](https://openai.github.io/openai-agents-python/handoffs/).
- Google’s A2A announcement describes protocol-defined tasks, status, artifacts, and capability discovery via Agent Cards; the collaboration model keeps agents as black boxes with their own state: [A2A interoperability](https://developers.googleblog.com/en/a2a-a-new-era-of-agent-interoperability/) and [black-box collaboration](https://developers.googleblog.com/how-a2a-is-building-a-world-of-collaborative-agents/).
- Anthropic’s long-running agent guidance recommends durable progress artifacts and Git history between sessions, rather than relying on a long context window: [Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents).
- OpenAI’s reasoning guidance documents model-dependent effort and the Responses request form: [Reasoning guide](https://developers.openai.com/api/docs/guides/reasoning). Codex model metadata is represented by `supported_reasoning_levels`: [Codex model protocol](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/openai_models.rs).

## Caller checklist

1. Fetch `/api/v2/models` and display only listed efforts for the selected model.
2. Omit `effort` for an empty catalog; do not guess a default or translate a value across wires.
3. Submit `{id, model, effort?}` in each stage route. Keep the provider `id` and model unchanged for retries.
4. Treat a validation error as a configuration error. Do not retry with another provider or lower effort automatically.
5. Treat a handoff as bounded untrusted data. Use machine evidence for decisions and preserve raw traces only in the local evidence ledger.

## Implemented files

- `fow/providers.py`: catalog effort metadata, route validation, Responses and CLI transport, no-fallback invocation.
- `fow/search.py`: automatic proposal handoff redaction.
- `tests/test_effort_providers.py`: transport, validation, and backwards-compatibility coverage.
