# RFC 0021: Versioned Local Hot-Loading Contract

## Scope

This slice provides a local, persistent contract for loading `workflow`,
`policy`, `skill`, and `config` records into the FOW runtime. It does not reload
Python modules, contact a release service, or dispatch remote work.

## Contract

Every record is addressed by `(teamId, resourceId, version)`. The payload is
canonicalized and stored with a SHA-256 checksum, schema version, compatibility
metadata, creator, and creation time. A checksum supplied by a caller must match
the payload; a version identifier is immutable after registration.

Compatibility currently checks the optional `runtimeVersion`, `schemaVersion`,
and `kinds` fields. The local runtime version is `1` for this contract.

## Activation and rollback

Registration never changes the active record unless `activate=true` is explicit.
Activation replaces the selected version and writes an activation-history row
and `audit_events` row in the same SQLite transaction. Rollback selects the
previous version from that history, validates its stored checksum, and performs
the same atomic replacement.

## Protected policy

`soul`, `global-policy`, and `global_policy` are protected identifiers. A policy
whose payload declares `scope: global` is protected as well. A protected version
requested for activation creates a `pending` proposal and leaves the current
active record unchanged. An explicit approval records the approver and then
activates the version in the same transaction; there is no silent overwrite.

## Local API

- `POST /api/v2/hot-load` registers a version; use `activate: true` for an
  explicit activation or `propose: true` for a protected proposal.
- `GET /api/v2/hot-load/{resourceId}` returns active state, versions, proposals,
  and audit events.
- `POST /api/v2/hot-load/{resourceId}/activate` activates an existing version.
- `POST /api/v2/hot-load/{resourceId}/rollback` rolls back to the previous
  version, or to the supplied version.
- `POST /api/v2/hot-load/{resourceId}/approve` approves a pending protected
  proposal and activates it.

The implementation is in `fow/hot_loading.py`; `FowStore` remains the SQLite
transaction authority and `FowApi` provides the local route surface.

## Read-path wiring

The local API passes the registry into the existing readers. Active
`workflow:{profile}` records feed `templates.template` and `templates.catalog`;
active `skill:{id}` records overlay `templates.library`, `suggest`, and `bind`;
`config:workflow` is merged as a default in the preview path, while explicit
request fields remain authoritative. The approved `global-policy` payload is
read by workflow handoff; a pending proposal is never visible to that path.
