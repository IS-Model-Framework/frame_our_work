# Frame Our Work 0.11.0

Frame Our Work（FOW）是面向内核实验、回归验证和团队协作的本地工作台。它把 Bot、工作流/DAG、候选试验、人工审批、运行事件、指标和产物放在同一份可追溯记录中，并提供本地 API、桌面 WebView 和团队服务适配层。

## 使用

要求 Python 3.11 或更高版本。安装测试和桌面依赖：

```powershell
python -m pip install -e ".[test,desktop,packaging]"
```

双击桌面程序默认使用钉钉登录，客户端配置保存在 `%LOCALAPPDATA%\FrameOurWork\client_config.json`。默认团队入口为 `https://fow.frame.infiscale.cn`；登录页或设置页可切换到本地模式并保存，环境变量 `FOW_LOGIN_MODE`、`FOW_SERVER_URL` 和 `FOW_SERVER_CA_FILE` 优先覆盖本地配置。

本地离线运行，不连接团队服务：

```powershell
python fow_app.py --no-server
```

无 WebView2 时使用系统浏览器：

```powershell
python fow_app.py --no-server --browser
```

默认数据库位于 `%LOCALAPPDATA%\FrameOurWork\simulation\work.db`。可用 `--db <path>` 指定独立数据库。团队服务未完成钉钉登录时不会开放本地开发模式；需要离线实验请明确使用 `--no-server`。

本地 API 默认监听 `127.0.0.1:4174`。它只允许 loopback 请求；不要把本地服务绑定到公网地址。需要离线实验请明确使用 `--no-server` 或 `--login-mode local`。IT 可通过外部环境变量 `FOW_SERVER_URL` 和可选的 `FOW_SERVER_CA_FILE` 统一下发团队 HTTPS 入口与 CA 文件；也可在启动时使用 `--server-url`、`--server-ca-file` 和 `--login-mode`，普通员工无需逐人导入证书。

## 配置

服务端示例配置在 `config/.env.example`，包括：

- `FOW_SERVER_HOST`、`FOW_SERVER_PORT`：团队服务监听地址和端口。
- `DINGTALK_CLIENT_ID`、`DINGTALK_CLIENT_SECRET`、`DINGTALK_CORP_ID`：企业应用凭据。
- `DINGTALK_REDIRECT_URI`：已登记的 HTTPS 回调地址。
- `FOW_SKYPILOT_TEAMS_JSON`：按 `CorpId:teamId` 绑定 SkyPilot Dashboard 的 JSON 配置；只接受无凭据、无查询参数/片段的可信 HTTPS 地址，不再支持全局回退。

桌面团队连接使用外部配置，不把真实地址或证书放入仓库：

```powershell
$env:FOW_SERVER_URL = "https://team.example.invalid"
$env:FOW_SERVER_CA_FILE = "C:\ProgramData\FrameOurWork\team-ca.pem"
python fow_app.py --browser
```

如果企业域名证书已由系统信任，可省略 `FOW_SERVER_CA_FILE`；如果 IT 下发专用 CA，程序只加载该 CA 并继续执行主机名校验。CA 文件不存在、损坏或 URL 不是无凭据的 HTTPS 根地址时，程序会明确报错，不关闭 TLS、不降级到 HTTP。示例域名为虚构值，真实值只应由 IT 通过环境或启动参数下发。

生产配置写入服务端私有的 `config/.env`，不要提交仓库、不要写入桌面包，也不要把密钥放进 URL、日志或前端资源。成员名单使用经管理员核验的企业 UnionId；`reader` 只读，`author` 可编辑和执行本人范围内的内容，`publisher` 额外可发布和接受版本。服务端先核对钉钉返回的企业身份，再按管理员维护的成员白名单、团队和角色返回权限；未配置、企业不匹配、用户未授权或权限被撤销时拒绝受限功能。SkyPilot Dashboard 入口由服务端再次检查 `execute` 权限，未授权用户即使已登录也收到拒绝，UI 不展示可用入口。钉钉登录只建立 FOW 团队会话，不代表 SkyPilot 单点登录，SkyPilot 仍由其独立认证负责。

团队服务的运行、事件、指标和产物接口位于 `/api/v2`。事件以 `(runId,eventId)` 幂等写入，服务端为每个 run 分配递增 `seq`；`afterSeq` 用于断点续传。产物下载统一使用 `/api/v2/runs/{runId}/artifacts/{artifactId}` 或 `/api/v2/artifacts/{artifactId}`，跨团队、跨 run 或未共享产物会被拒绝。

## 安全边界

- 本地服务只用于本机实验，默认不提供匿名团队访问，也不替代企业登录。
- 团队服务应放在受信 HTTPS 域名后，密钥文件使用最小权限；修改成员权限后应重启服务使会话失效。
- FOW 不代理、不自动登录、不转发 SkyPilot 凭据；Dashboard 地址必须按企业和团队绑定，且为无凭据、无查询参数/片段的可信 HTTPS 地址。FOW 只跳转到 SkyPilot 原生登录页，用户在上游独立输入账号和密码。
- 审批测试夹具只模拟审批请求，不代替真实审批，不修改现有任务。归档前应确认 run、候选、事件、指标和产物属于同一条记录，不能拼接不同 run 的证据。
- `numpy-attention-v1` 是真实本地 CPU 执行；`pallas-sim-v2` 是模拟器。二者都不能证明 TPU ISA、TPU 性能、钉钉登录或 SkyPilot 登录成功。

## Windows 构建

构建单文件可执行程序：

```powershell
python -m pip install -e ".[packaging,desktop]"
python packaging\windows\build.py
```

输出为 `packaging\dist\windows\0.11.0\frame-our-work.exe`。安装包需要本机安装 Inno Setup 6，并执行：

```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" packaging\windows\setup.iss
```

没有 Inno Setup 时只能交付 exe，不能声称已生成 Setup 安装包。当前项目未提供 macOS 打包流程；只有在本机存在 macOS 构建环境时才构建 Mac 包，不擅自申请云资源。

## 验证

```powershell
python -m pytest -q
python -m ruff check .
python packaging\windows\build.py
```

浏览器冒烟应覆盖本地页面、SkyPilot 模拟点击和 Kernels 切换；团队验收应使用独立临时数据库、真实本地 CPU 任务和 loopback Hub 两客户端，核对审批前后状态、审计同步、指标、产物内容、权限隔离、拒绝重跑、幂等和 `afterSeq`。

测试夹具、CPU、模拟器和 loopback Hub 只证明本地代码路径和协议行为。它们不证明真实 TPU 硬件、企业钉钉凭据、真实 SkyPilot 集群或生产网络部署；这些边界必须单独使用相应环境和凭据验证。
## Team server deployment

Ubuntu Hub deployment, TLS requirements, the Nginx 443 template, desktop `FOW_SERVER_URL` configuration, and the DingTalk OAuth order are documented in `server/README.md` and `RFC/0020-server-onboarding.md`. The repository does not contain a production company address or credentials.
