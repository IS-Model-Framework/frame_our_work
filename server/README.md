# FOW 团队服务 · 内网试点

所有路径以 IT 指定的部署根目录为准。使用 Python 3.12 标准库，仅启动团队 API，不加载桌面执行器。`config/tls.key`、`config/tls.crt` 为部署环境的 TLS 身份；私钥不得进入仓库或桌面包。桌面客户端通过外部 `FOW_SERVER_URL` 和可选 `FOW_SERVER_CA_FILE` 配置连接，并严格校验证书与主机名。服务默认拒绝匿名访问。旧实验快照不导入团队数据库。

## 请 IT 办理

1. 由企业管理员创建或授权一个企业内部应用 Frame Our Work，启用网页登录，发布到试点成员，开通「通讯录个人信息读权限」（读取本人 UnionId）。网页登录使用 `scope=openid corpid`，换码未返回本企业 CorpId 时服务拒绝登录。不需要机器人或全员通讯录。
2. 分配浏览器可达的 HTTPS 域名与受信证书。精确登记 `https://<域名>/api/v1/auth/dingtalk/callback`，由公司网关仅将这个 GET 路径转到 IT 管理的团队服务，校验后端证书，保留查询参数，但不记录查询字符串。放行受管桌面至团队服务，服务端向 api.dingtalk.com 出站 443，浏览器访问 login.dingtalk.com。无需将数据库或桌面服务暴露到网络。
3. 按 `config/.env.example` 把企业 CorpId、应用 Client ID、Client Secret 和完整回调地址写入 `config/.env`，UTF-8，值不加引号。密钥通过企业密钥渠道下发，权限 600。请 IT 轮换虚拟机初始密码、限制 SSH 登录后再录入生产凭据。
4. 在 `config/members.json` 写入**经企业管理员核实的本企业 UnionId** 到团队和角色的映射。不要用手机号或显示名代替。当前是人工名单，不自动同步离职。调整名单或撤权须重启，所有会话同时失效。示例：

```json
{"替换为真实UnionId":{"corpId":"替换为实际CorpId","team":"infra","handle":"qihang","role":"author"}}
```

`reader` 只读；`author` 和 `publisher` 可同步本人任务摘要、分享自己的资料，不能改写他人的记录。这里没有额外的发布审批流程。内容为成员分享，不是经过独立签名的验收证明。

## 运行

在指定目录进入 `umask 077`，首次从示例创建 `.env`（已有文件不要覆盖）。用 `nohup bash scripts/start_server.sh >>logs/server.log 2>&1 </dev/null &` 启动。停止前核对 `data/server.pid` 对应进程的命令和工作目录，再向该 PID 发 TERM。没有修改系统自启，VM 重启后需重新启动。证书到期前需重新分发公有证书或改用受信域名。备份使用 SQLite 在线 backup API，目标也放在 data 内，不单独复制活动中的主文件。

`GET /health` 仅报告就绪状态；`GET /api/v1/session`、`GET /api/v1/sync/pull?after=0&wait=20`、`POST /api/v1/sync/push` 要求 FOW 会话。登录的 start 和 finish 为 POST；浏览器 GET 回调不返回令牌。登录配对 5 分钟，内存会话 8 小时。验收：两位同组成员、另一组和非成员各一位，核对增量可见、只读、拒绝跨组、退出、过期及撤权。模拟测试不能替代企业实登。
可选的 `FOW_SKYPILOT_TEAMS_JSON` 按 `<CorpId>:<teamId>` 为每个团队绑定受认证的 SkyPilot TPU Dashboard 入口，例如 `{"corp:infra":{"enabled":true,"url":"https://sky.example.invalid"}}`。FOW 不接受全局 Dashboard 地址，不接受 HTTP、凭据、查询参数或片段；只有当前钉钉企业和团队的显式绑定、且当前成员拥有 `execute` 权限时才返回 HTTPS 地址。FOW 不代理 Dashboard、不自动登录、不转发凭据；桌面只跳转到 SkyPilot 原生登录页，用户在上游独立输入账号和密码。缺少、停用、未知团队或不合法配置会返回明确状态，不影响 Kernels 监控。

## Ubuntu first deployment

The Hub is a TLS server on the private bind address from `config/.env`; it is not an HTTP server. There is no systemd unit in this release. The startup script runs only from the service root and now stops with an actionable message when `.env`, `tls.crt`, or `tls.key` is missing.

1. Put the release checkout under an IT-managed root, for example `/srv/frame-our-work`, and run the following from that root:

```bash
python3 --version                 # Python 3.11 or newer
install -d -m 700 config data logs
install -m 600 config/.env.example config/.env
install -m 600 config/members.json.example config/members.json
```

2. Edit `config/.env` with the real `CorpId`, AppKey, AppSecret, and exact HTTPS callback. Keep `FOW_SERVER_HOST=127.0.0.1` and `FOW_SERVER_PORT=8080` when Nginx is on the same host. Install the Hub certificate and key as `config/tls.crt` and `config/tls.key`; the certificate SAN must match the hostname used by Nginx when it verifies the Hub upstream, and the key must be mode `600`.

3. Replace the placeholder UnionId, CorpId, team, handle, and role in `config/members.json` with the administrator-verified values. The file is required for `dingtalkConfigured=true`; missing or empty members keep the service running but disable the login button.

4. Start and inspect the service from the root:

```bash
bash scripts/start_server.sh > logs/server.log 2>&1 &
curl --fail --silent --show-error \
  --cacert /path/to/fow-hub-ca.pem \
  --resolve fow.example.invalid:8080:127.0.0.1 \
  https://fow.example.invalid:8080/health
```

The expected response is JSON with `ok: true`, `mode: "team"`, `authRequired: true`, and `dingtalkConfigured: true` after all deployment values are present. A `false` value for `dingtalkConfigured` means the Hub is reachable but its login configuration is incomplete; it is not an anonymous fallback.

## Nginx HTTPS gateway

Use the checked-in `server/nginx/fow.conf.example` as the site template. Replace `fow.example.invalid` and the certificate paths before enabling it. The template redirects port 80 to 443 and proxies **all** paths to `https://127.0.0.1:8080`; do not proxy only the callback, because the desktop also needs `/health`, `/api/v1/auth/dingtalk/start`, `/api/v1/auth/dingtalk/finish`, session, and sync paths. `proxy_ssl_verify` remains enabled, and `proxy_ssl_trusted_certificate` must contain the CA that signed `config/tls.crt`. Its access-log format uses `$uri` instead of `$request`, so OAuth query parameters are not written to the access log.

```bash
install -m 644 server/nginx/fow.conf.example /etc/nginx/sites-available/frame-our-work
ln -s /etc/nginx/sites-available/frame-our-work /etc/nginx/sites-enabled/frame-our-work
nginx -t
systemctl reload nginx
```

The public certificate on Nginx and the Hub certificate may be different. In either case, the Hub certificate must be trusted by Nginx and contain the value used by `proxy_ssl_name`; never change the upstream to `http://` or disable upstream certificate verification.

## Desktop configuration and OAuth order

The desktop defaults to DingTalk login and `https://fow.frame.infiscale.cn`; it stores the selected mode and endpoint in `%LOCALAPPDATA%\FrameOurWork\client_config.json`. Configure the exact HTTPS origin (no path or query) and, when the company CA is not in the operating system trust store, its CA file:

```powershell
$env:FOW_SERVER_URL = "https://fow.example.invalid"
$env:FOW_SERVER_CA_FILE = "C:\ProgramData\FrameOurWork\fow-hub-ca.pem"
python fow_app.py --login-mode dingtalk --browser
```

For offline experiments use `python fow_app.py --login-mode local --browser` or select **本地模式** in the login/settings page. The local-only API remains loopback-bound and never accepts a non-local HTTP team URL.

For development and test integration, the Hub also has a deterministic `MockAuthProvider`. Enable it only with `FOW_ENV=development` (or `test`) and `FOW_MOCK_AUTH_ENABLED=true`; it creates the same short-lived Bearer session and principal permissions as DingTalk, but does not read DingTalk credentials, redirect configuration, or `members.json`. The provider is rejected in all other environments and is not a production login fallback.

The desktop first calls its local `/api/v2/server/session`; the bridge then calls Hub `GET /health`. After the login button is enabled, it calls Hub `POST /api/v1/auth/dingtalk/start`, opens the returned official `https://login.dingtalk.com/oauth2/auth?...` URL, and waits for DingTalk to call the registered `GET /api/v1/auth/dingtalk/callback` with `state` and `authCode`. The desktop polls Hub `POST /api/v1/auth/dingtalk/finish` until the five-minute pairing expires; only then does it create the authenticated team session and start sync.

For a clean acceptance, verify the public endpoint with a strict client before opening the desktop:

```bash
curl --fail --silent --show-error --max-redirs 0 \
  --cacert /path/to/public-or-company-ca.pem \
  https://fow.example.invalid/health
```

## Run observability API

The local and authenticated team APIs expose the same run contract:

```text
GET  /api/v2/runs/{runId}
GET  /api/v2/runs/{runId}/events?afterSeq=0&limit=100
POST /api/v2/runs/{runId}/events
POST /api/v2/runs/{runId}/metrics
POST /api/v2/runs/{runId}/artifacts
GET  /api/v2/artifacts/{artifactId}
GET  /api/v2/runs/compare?ids={runId1},{runId2}
GET  /api/v2/runs/{runId}/artifacts/{artifactId}
GET  /api/v2/teams/{teamId}/assets?kind=bot|template|skill|memory
POST /api/v2/teams/{teamId}/assets/{assetId}/publish
POST /api/v2/teams/{teamId}/assets/{assetId}/accept
POST /api/v2/teams/{teamId}/assets/{assetId}/execute
GET  /api/v2/teams/{teamId}/assets/{assetId}/download
```

Event writes are idempotent by `(runId,eventId)` and the server assigns a
monotonic `seq` per run. Event envelopes retain both `eventType` and `type`,
plus `botId`, `botVersion`, `invocationId`, `parentInvocationId`, `actor`, and
`data`; old event records remain readable. Metrics may include
`e2e_time_ms`, `roofline_pct`, `baseline_ratio`, `measurement_basis`,
`baseline_version`, and `optimization_summary`.

Team assets are immutable by `(teamId, assetId, version)`; publishing or
accepting creates a new version. Default permissions are reader=`read,download`,
author=`read,execute,edit,download`, and publisher adds `publish,accept`;
members may override this list explicitly. An artifact with `shared=false` is
only a local index and cannot be downloaded.
