# Frame Our Work (FOW)

Frame Our Work 是面向内核优化、离线回归和团队复查的工程工作台。它把任务合同、可复用 Bot、模板/DAG、运行事件、人工门禁、指标和产物放进同一条可追溯记录，提供 Windows 桌面端、浏览器端、本地 API 和可选团队服务。

FOW 是控制台和证据账本，不是聊天应用、任意代码执行器或 TPU 集群本身。Agent 可以提出方案和调用受控的下游 Bot；真正的执行由固定模板、代码入口、权限和验收门禁约束。模拟器、CPU 实测和 TPU 作业必须分开看，前者不能证明后者。

## 当前状态

| 能力 | 当前状态 |
| --- | --- |
| 本地桌面/WebView、系统浏览器和 loopback API | 已实装，默认 SQLite 本地记录 |
| 模板、合同冻结、版本化阶段、事件、指标、产物和导出 | 已实装，见 [RFC 导航](RFC/README.md) |
| Bot 库：Agent 驱动、强代码约束 `code_only`、版本和大圆桌邀请 | 已实装；内置 Bot 只读，自定义 Bot 按所有者/编辑者控制 |
| Agent 路由、模型目录、思考强度和受控交接 | 本地路由已实装；模型凭据和实际模型调用依赖本机已配置的来源 |
| `ProtoSamples的TPU验证` 模板 | 名称沿用业务定义；当前 profile 是 `proton-samples-cpu-v1`，只做隔离 CPU 验证，不连接 TPU |
| PallasKernels/Flex TPU 提交 | FOW 有 prepare/submit/sync/export 路径，但依赖外部 SkyPilot、固定源码、权限和付费资源；本仓库没有把首跑写成成功 |
| 团队服务、钉钉登录和资产同步 | 服务端/API 已实现；真实域名、证书、钉钉应用和成员名单仍需 IT 部署与联调 |
| 记忆自动刷新 | 计划字段和本地状态展示已存在；服务端调度仍可能显示“刷新时间已保存，自动刷新未接通” |

### 首跑和证据口径

`RFC/0017-versioned-stage-contracts.md` 记录的 Flex 共享池首轮预检返回 `UNHEALTHY`，没有 Job ID，也没有设备成绩。这是未完成/未通过的首跑，不是 TPU 验收成功。任何“硬件通过”都必须同时有真实作业身份、运行事件、指标和可下载产物；本地测试、模拟器和 CPU 结果不能替代它。

后续计划以 RFC 和硬件/IT 联调结果为准，至少包括真实 ProtonSamples TPU 路径、团队部署验收、真实 SkyPilot 作业闭环和自动记忆刷新。它们不属于本 README 的当前可用能力。

## 安装与启动

要求 Python 3.11 或更高版本。Windows 上从仓库根目录执行：

```powershell
python -m pip install -e ".[test,desktop]"
python fow_app.py --no-server --browser
```

第二条命令启动本地离线模式并用系统浏览器打开页面。需要桌面 WebView2 时，省略 `--browser`：

```powershell
python fow_app.py --no-server
```

也可以使用安装后的入口：

```powershell
frame-our-work --no-server --browser
```

常用启动参数：

- `--webview`：使用桌面 WebView（默认）；需要 `desktop` extra。
- `--browser`：使用系统浏览器并打开本地页面。
- `--no-browser`：只监听 loopback，不自动打开浏览器。
- `--no-server`：禁用团队服务同步，强制本地模式。
- `--db <path>`：指定 SQLite 文件；父目录会自动创建。
- `--port <port>`：非桌面模式的本地端口，默认 `4174`。
- `--login-mode local|dingtalk`、`--server-url <https-origin>`、`--server-ca-file <path>`：覆盖团队连接配置。

本地 API 只应绑定 `127.0.0.1`。不要把开发端口暴露到公网，也不要用 HTTP 团队地址替代 HTTPS。

## 本地模式与团队模式

### 本地离线模式

本地模式适合开发、CPU 验证、模板编辑和协议测试：

```powershell
python fow_app.py --no-server --browser --db .\data\local.db
```

默认数据库为 `%LOCALAPPDATA%\FrameOurWork\simulation\work.db`。客户端配置为 `%LOCALAPPDATA%\FrameOurWork\client_config.json`；团队地址和 CA 文件由环境变量或启动参数提供，不要把真实地址、证书或密钥提交到仓库。

### 团队模式

团队模式仍由每台桌面进程提供本地 API，桌面桥接到 IT 部署的 HTTPS Hub：

```powershell
$env:FOW_LOGIN_MODE = "dingtalk"
$env:FOW_SERVER_URL = "https://<team-host>"
$env:FOW_SERVER_CA_FILE = "<path-to-company-ca.pem>"
python fow_app.py --browser
```

`FOW_SERVER_CA_FILE` 仅在企业 CA 不在系统信任库时需要。程序保持 HTTPS、证书和主机名校验；CA 不存在、URL 含路径/查询参数、或 URL 不是 HTTPS 根地址时应报错，不会降级到 HTTP。

团队登录只建立 FOW 会话，不代表 SkyPilot 登录。FOW 不收集、存储或转发 SkyPilot 凭据，SkyPilot 由其原生页面独立认证。Hub 的 Ubuntu/TLS/Nginx/钉钉步骤见 [团队服务部署](server/README.md) 和 [RFC 0020](RFC/0020-server-onboarding.md)。

团队服务的运行观察接口包括：

```text
GET  /api/v2/runs/{runId}
GET  /api/v2/runs/{runId}/events?afterSeq=0&limit=100
GET  /api/v2/runs/{runId}/artifacts/{artifactId}
GET  /api/v2/artifacts/{artifactId}
GET  /api/v2/runs/compare?ids={runId1},{runId2}
```

事件以 `(runId,eventId)` 幂等写入，服务端为每个 run 分配递增 `seq`；`afterSeq` 用于断点续传。跨团队、跨 run 或未共享的产物必须被拒绝。

## Agent、代码 Bot 与复用

在左侧进入“Bot”打开 Bot 库。Bot 是带身份和版本的可复用执行单元，不等同于一次调用。

### 两种执行模式

- **Agent 驱动**：可选择本地发现的 Agent/模型来源、模型和可选 reasoning effort，可配置受控的 `callable_bots` 白名单。Agent 只能在阶段合同允许的范围内提出或转交工作；验收仍读取执行证据。
- **强代码约束 `code_only`**：必须填写 `code_entrypoint`，不携带 Agent、模型、思考强度，也不能动态唤起其他 Bot。适合合同、测试、比较、验收等确定性阶段。

新建 Bot 时可填写业务域、可见性、灵魂与原则、记忆引用、Markdown 技能、约束 JSON 和人工验收门禁。复制 Bot 会创建新的 Bot ID；编辑已有自定义 Bot 会以当前最新版本为基线发布新版本。内置 Bot、经验资产和历史版本只读。

Agent 来源由“设置”中的本地模型目录提供。没有可用模型时，Agent Bot 仍可保存合同，但执行会在路由校验或调用阶段失败。FOW 不替用户登录模型供应商；不要在未批准的环境点击模型测试或触发真实模型调用，也不要把 API key 写入合同、日志、URL 或前端资源。

### 模板、版本和经验库

1. 从“模板”选择业务模板和明确版本，或从“新建任务”进入模板选择。
2. 按需要选择阶段版本、Agent 路由和可复用技能/经验节点，先生成合同草稿。
3. 人工检查目标、工作负载、预算、源码修订、Bot 拓扑和门禁，确认后冻结合同。
4. 冻结后，运行记录捕获实际选择的 Bot、版本、模型来源和阶段上下文；编辑模板只会保存新版本，不改写历史合同。

归档验收任务可以沉淀 memory、skill 或固化技能包。新任务复用它们时仍需按当前合同重新测量，不能继承旧任务的“通过”状态。经验库里的版本、适用范围和来源证据应与运行记录一起复查。

### 邀请和执行不是一回事

- **邀请**：在运行“大圆桌”中动态加入一个 Bot，记录邀请人、版本和理由；它不修改已冻结模板的依赖边，也不等于已经执行。
- **执行**：按冻结合同启动阶段或资产的执行器，产生 run、事件、指标和产物，可能触发人工门禁或外部资源。

通常流程是“建草稿 → 合同确认/冻结 → 执行 → 查看证据 → 人工验收/驳回 → 复测或归档”。拒绝验收会冻结下游并允许按新的 attempt 重试。`ProtoSamples` CPU profile 更严格：固定图、固定参数，只允许从冻结合同启动一次，不允许手工邀请、补录或改判。

## ProtoSamples：名称是 TPU，当前实现是 CPU

界面模板名是“ProtoSamples的TPU验证”，但代码中的 profile 是 `proton-samples-cpu-v1`。当前实现的行为是：

- 固定 ProtonSamples checkout 和三个 third-party checkout 的提交；
- 从预先生成的 `discovery.json` 读取完整 pytest 清单；
- 执行 `pytest -m not tpu`，跳过标记为 `tpu` 的用例；
- 在隔离环境中强制 `JAX_PLATFORMS=cpu`、离线网络和只允许本地测试工具；
- 输出逐例状态、pytest 退出码、执行/编译时间和原始日志；
- 只有全部非 TPU 用例通过、报告完整且进程正常退出，验证才判定通过。

FOW 当前没有 ProtonSamples TPU 执行入口。不要把这个模板的标题、CPU 结果或 `pallas-sim-v2` 模拟结果写成 TPU ISA、TPU 性能或真实硬件验收。

### Proton CPU 的前置目录

Proton CPU 模板只在 `FOW_PROTON_HOME` 与当前数据库匹配时出现。集成负责人需要预先准备以下白区目录；本仓库当前没有一个安全的“初始化 ProtonSamples”命令：

```text
<proton-home>/
  env/Scripts/python.exe       # Windows 隔离环境；Unix 为 env/bin/python
  source/                      # ProtonSamples 固定 checkout
  source/third_party/PallasKernels/
  source/third_party/ProtonFramework/
  source/third_party/llm-config/
  discovery.json               # 固定清单，必须已由受控发现流程生成
  run.db                       # FOW 本地数据库，必须与 --db 相同
```

当前代码锁定的主仓库和 third-party refs 位于 `fow/proton.py`；启动前必须保证 checkout 干净、提交匹配，且隔离环境中的 JAX 版本和设备检查通过。不要把个人路径、账号或凭据写进这个目录结构的文档示例。

### 从 FOW 启动 CPU 验证

```powershell
$env:FOW_PROTON_HOME = "<proton-home>"
python fow_app.py --no-server --browser --db "$env:FOW_PROTON_HOME\run.db"
```

然后在页面中：

1. 打开“模板”，选择“ProtoSamples的TPU验证 · v1”，点击“新建 CPU 验证草稿”。
2. 检查发现清单和固定源码摘要，点击“确认并冻结清单”。CPU 模板不接受自定义参数，预算固定为一次。
3. 点击“启动一次 CPU 验证”。这会执行固定的 `code_only` 图，而不是启动 TPU 或 SkyPilot 作业。
4. 在任务的“逐例结果/产物”区域查看 `manifest.json`、`results.json`、`summary.json`、`cpu.log` 和 `case-*.json`。

如果 `discovery.json` 缺失、清单摘要不匹配、源码有未提交修改、提交不匹配，或数据库不是 `<proton-home>\run.db`，模板会不可见或在冻结/启动时拒绝。不要绕过这些检查改跑任意命令。

## PallasKernels/Flex：真实 TPU 路径

Flex 模板是当前仓库中与 TPU 相关的工作流。它的流程是：冻结合同 → 离线 lowering/静态筛选 → 准备作业包 → 人工检查 → 显式提交 SkyPilot 作业 → 用已确认的 Job ID 同步 → 独立复测 → 仅对验证通过的分支导出。

FOW 不会替你提供 TPU、SkyPilot 登录或付款授权。提交动作会调用外部 SkyPilot 环境，可能产生费用；本 README、单元测试和本地模拟都不会替代真实作业验证。排查时先查看任务的“执行记录”和“连接诊断”，核对作业名、Job ID、状态、XPlane/日志和产物是否属于同一个 run；若预检是 `UNHEALTHY` 或没有 Job ID，应保持失败/未完成状态，不能手工填成成功。

## 权限、凭据和配置

服务端私有配置从 [`config/.env.example`](config/.env.example) 开始，不要提交真实 `config/.env`、TLS 私钥、钉钉 Secret、CA 文件或成员名单。主要配置：

- `FOW_SERVER_HOST`、`FOW_SERVER_PORT`：Hub 的私有监听地址和端口。
- `DINGTALK_CLIENT_ID`、`DINGTALK_CLIENT_SECRET`、`DINGTALK_CORP_ID`、`DINGTALK_REDIRECT_URI`：企业登录配置。
- `FOW_SKYPILOT_TEAMS_JSON`：按 `<CorpId>:<teamId>` 绑定可信 HTTPS Dashboard；不得含凭据、查询参数或片段，不支持全局回退。
- `FOW_SERVER_URL`、`FOW_SERVER_CA_FILE`、`FOW_LOGIN_MODE`：桌面端外部配置，优先于本地客户端配置文件。

默认权限边界如下：

- `reader`：读取和下载允许共享的内容，不能上传或执行受限操作。
- `author`：在本人范围内编辑/执行并分享任务摘要和资产。
- `publisher`：在已有同步权限上发布、接受版本；具体成员权限仍以 Hub 配置为准。
- SkyPilot Dashboard：服务端按当前企业、团队和 `execute` 权限再次检查；无权限时不展示入口。

成员变更和撤权由 IT 维护经核验的企业 UnionId 名单；按部署说明重启服务后使会话失效。FOW 不代理企业凭据，也不把钉钉登录当成 SkyPilot 单点登录。

## 日志、产物和失败定位

先在任务详情中打开“执行记录”“产物与大圆桌”和对应 Bot 阶段，再按下面顺序定位：

1. 看任务状态和最近事件：合同是否冻结、哪个 Bot/版本执行、是否等待门禁、失败发生在哪个阶段。
2. 看合同和运行摘要：`contract.json`、`summary.json`、指标中的 `exitCode`、计数、耗时、硬件和源码修订。
3. 看阶段日志和逐例产物：通用运行通常有 `run.log`；Proton CPU 还提供 `cpu.log` 与 `case-*.json`。
4. 看共享边界：团队资产、run 和 artifact 必须属于同一团队和授权范围；事件可用 `afterSeq` 断点续传。

Proton CPU 的 `summary.json` 重点看 `counts`、`exitCode`、`invalidReport`、`error` 和 `finishedAt`；`failed` 表示测试失败，`blocked` 表示没有完整报告，标记为 `tpu` 的用例会记录为跳过。任何缺失产物或清单不一致都应保留为失败证据。

常见问题：

- **页面打不开**：安装 `desktop` extra 后使用 WebView；没有 WebView2 时改用 `--browser`。
- **看不到 Proton 模板**：确认 `FOW_PROTON_HOME` 是绝对路径，数据库正是 `<proton-home>\run.db`，并且清单/源码已准备好。
- **源码不匹配或有改动**：按错误指向检查固定 checkout 和 third-party checkout 的 `HEAD` 及工作区状态；不要在白区任务中直接修改源码。
- **团队连接失败**：先检查 `GET /health`、HTTPS 主机名、CA 文件和 VPN/内网，再检查钉钉企业、成员 UnionId 和角色；不要关闭 TLS。
- **SkyPilot 入口不存在**：本地模式不提供 Dashboard；团队模式还需要服务端显式绑定和 `execute` 权限。
- **Agent 执行失败**：在设置检查模型来源、模型名和 reasoning effort 是否被目录声明；不要把失败改写成代码 Bot 的成功结果。

## 团队部署

Hub 使用部署根目录下的 `config/.env`、`config/members.json`、`data/` 和 `logs/`。`config/tls.crt` 与 `config/tls.key` 仅在 Hub 自己终止 TLS（`FOW_SERVER_TLS=true`）时作为 Hub TLS identity 使用。本公共域名部署设置 `FOW_SERVER_TLS=false`，由 Nginx 持有公网证书并终止 TLS，再通过 loopback HTTP 代理到 `127.0.0.1:8080`；此模式下 Hub 不加载这两个文件。完整步骤、Nginx 443 模板、证书校验、钉钉 OAuth 顺序和观测 API 见 [server/README.md](server/README.md)；产品/协议背景见 [RFC/0020-server-onboarding.md](RFC/0020-server-onboarding.md)。

部署要点：

1. IT 在受管 Ubuntu 根目录准备私有配置、TLS 证书和经核验的成员名单。
2. 从服务根目录执行 `bash scripts/start_server.sh`，检查 `GET /health` 返回 `ok=true`、`mode=team`、`authRequired=true`，并且配置完整。
3. 用受信 HTTPS 网关代理全部路径，而不是只代理 OAuth callback；桌面还需要 health、登录 start/finish、session 和同步路径。
4. 再由桌面通过 `FOW_SERVER_URL` 和可选 `FOW_SERVER_CA_FILE` 连接，完成钉钉登录后才开始团队同步。

## 开发与测试

不触发真实任务、TPU、SkyPilot、Flex 提交或付费 API 的常规本地检查：

```powershell
python -m pytest -q
python -m ruff check .
```

浏览器/WebView 脚本是 opt-in 验证，是否访问真实模型、源码或外部服务取决于参数和环境；运行前先阅读脚本帮助和仓库状态。Windows 打包会实际调用 PyInstaller 并写入 `packaging\dist`，只在需要发布包时执行：

```powershell
python -m pip install -e ".[packaging,desktop]"
python packaging\windows\build.py
```

只有安装 Inno Setup 6 后才可以生成 Setup 安装包；命令和 TLS/Hub 部署说明见 [server/README.md](server/README.md)。本仓库当前没有 macOS 打包流程，也不应为此擅自申请云资源。

## 进一步阅读

- [RFC 导航](RFC/README.md)：按问题查找产品、合同、模板、团队和验收协议。
- [模板工作区](RFC/0016-template-workspace.md)：模板、模型来源、经验和工作图。
- [版本化阶段合同](RFC/0017-versioned-stage-contracts.md)：阶段版本、证据和首跑记录。
- [模型交接](RFC/0019-model-handoff.md)：Agent 路由、reasoning effort 和受控交接。
- [团队服务部署](server/README.md)：IT 配置、TLS、钉钉和 Nginx。

许可证和分发范围以 `pyproject.toml` 中的内部开发许可为准，发布前请先走团队审批。
