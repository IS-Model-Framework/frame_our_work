# FOW team server onboarding

Status: the HTTPS team API is implemented. IT-managed external configuration is still required for real login.

## Scope

- Deployment endpoint: supplied by IT; no production address is stored in this repository.
- Service root: supplied by the deployment environment.
- Database: `data/team.sqlite3`
- Runtime: Python 3.12 standard library; no sudo, systemd, `/etc`, or global package install.
- Every server operation is restricted to the service root.
- The server stores team task summaries, cursors, and explicitly shared experience assets.
- Each user's CC Switch, model API, token, raw prompts, full evidence, and local repository remain on that user's computer.

## Runtime path

```text
Desktop -> local FOW API -> HTTPS /api/v1 -> team.sqlite3
                         \-> DingTalk OAuth (server-side secret only)
```

The desktop defaults to local-only mode. IT may provide an HTTPS team URL and optional CA file through `FOW_SERVER_URL` and `FOW_SERVER_CA_FILE`; the client keeps certificate and hostname verification enabled and rejects malformed configuration. Before DingTalk login, business APIs reject access; the app does not silently fall back to anonymous team mode. After login, the desktop uses cursor-based long polling, sends only allowlisted task summaries, and uploads skills/nodes only after an explicit Share action. Same-team members can read. Writes are owner-scoped and version conflicts return 409. Reader accounts cannot upload.

## IT one-time setup

### 1. Create the DingTalk enterprise internal app

Create or authorize `Frame Our Work` in DingTalk Open Platform and provide: `CorpId`, application `AppKey` (server field `DINGTALK_CLIENT_ID`), and `AppSecret` (server field `DINGTALK_CLIENT_SECRET`). End users do not enter these values; the desktop only shows `Use DingTalk login`.

Official references:

- https://open.dingtalk.com/document/orgapp/obtain-identity-credentials.md
- https://open.dingtalk.com/document/orgapp/obtain-user-token.md
- https://open.dingtalk.com/document/orgapp/dingtalk-retrieve-user-information.md

### 2. Callback and network

Provide a browser-reachable HTTPS company domain with a company-issued certificate and register exactly:

```text
https://<company-domain>/api/v1/auth/dingtalk/callback
```

The gateway should proxy this GET path to the IT-managed HTTPS service endpoint:

```text
https://<IT-team-service>/api/v1/auth/dingtalk/callback
```

Allow managed desktops to reach the IT team service, the server to reach `api.dingtalk.com:443`, and browsers to reach `login.dingtalk.com`. Preserve `state` and `authCode` query parameters and do not log the query string.

### 3. Write server configuration

Only write these values to the deployment environment's private `config/.env`, using IT's secret channel for the secret:

```text
# Set by IT for the deployment environment.
FOW_SERVER_HOST=<IT-bind-address>
FOW_SERVER_PORT=8080
DINGTALK_CLIENT_ID=<AppKey>
DINGTALK_CLIENT_SECRET=<AppSecret>
DINGTALK_CORP_ID=<CorpId>
DINGTALK_REDIRECT_URI=https://<company-domain>/api/v1/auth/dingtalk/callback
```

Never put `AppSecret` in the EXE, chat, Git, or desktop config.

### 4. Map members

After the administrator verifies each enterprise identity, write `config/members.json` under the service root:

```json
{
  "<realUnionId>": {
    "corpId": "<CorpId>",
    "team": "infra",
    "handle": "qihang",
    "role": "author"
  }
}
```

`reader` is read-only; `author` can publish owned task summaries and explicitly shared assets; `publisher` currently has the same sync permissions as `author`. Member changes require a service restart and invalidate active sessions.

## Start and verify

```bash
cd <IT-deployment-root>
nohup bash scripts/start_server.sh > logs/server.stdout 2>&1 < /dev/null &
```

Verify `GET https://<IT-team-service>/health`. Real acceptance must include two same-team users, one other-team user, one unlisted user, and one reader. Check login, incremental pull, read-only behavior, cross-team isolation, version conflict, logout, and revocation. Simulation tests do not replace enterprise login.

The release does not include a systemd unit. `scripts/start_server.sh` is the service definition and requires readable `config/.env`, `config/tls.crt`, and `config/tls.key` before it starts. The Hub binds `FOW_SERVER_HOST:FOW_SERVER_PORT` (the example is `127.0.0.1:8080`) and speaks TLS itself, so a same-host Nginx gateway must use `proxy_pass https://127.0.0.1:8080` with upstream certificate verification enabled. The complete site template is `server/nginx/fow.conf.example`; it proxies all paths, not only the callback, because the desktop first needs `/health` and then the `start`, callback, `finish`, session, and sync paths, and its access log format omits OAuth query strings.

For a first Ubuntu deployment, install the release under an IT-managed root, copy `config/.env.example` to `config/.env` with mode `600`, copy `config/members.json.example` to `config/members.json`, install the Hub certificate and key with the key at mode `600`, then run `bash scripts/start_server.sh > logs/server.log 2>&1 &`. Verify the private listener with a strict `curl --cacert <hub-ca.pem> --resolve <host>:8080:127.0.0.1 https://<host>:8080/health`; only a JSON response with `ok=true`, `mode=team`, `authRequired=true`, and `dingtalkConfigured=true` is ready for the public gateway.

The desktop has no production URL default. Set `FOW_SERVER_URL` to the HTTPS origin without a path or query, and optionally set `FOW_SERVER_CA_FILE` to the company CA bundle; the client keeps hostname and certificate verification enabled and never falls back to HTTP. The OAuth sequence is local session probe, Hub `GET /health`, Hub `POST /api/v1/auth/dingtalk/start`, official DingTalk browser authorization, Hub callback `GET /api/v1/auth/dingtalk/callback`, and desktop polling of Hub `POST /api/v1/auth/dingtalk/finish`.

SkyPilot is configured by `FOW_SKYPILOT_TEAMS_JSON`, keyed by `<CorpId>:<teamId>`, with an explicit `enabled` flag and a trusted HTTPS URL. The service does not fall back to a global URL or accept HTTP; it checks the authenticated enterprise/team binding and `execute` permission on every request. FOW only opens the upstream SkyPilot native login page and never collects, stores, or forwards SkyPilot credentials.

## Current gap

The DingTalk credentials, company HTTPS domain/certificate, callback gateway, and verified member UnionId list are deployment inputs rather than repository defaults. Therefore local verification can cover startup, TLS health, anonymous rejection, and simulated OAuth pairing, while real enterprise login, company DNS, Nginx, and DingTalk permissions still require an authorized IT deployment.
