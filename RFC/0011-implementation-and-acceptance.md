# RFC-0011：0.5 历史实现与验收追踪

当前工作台见 [0013 本机实验](0013-local-experiments.md)。下文保留原版本的界面和验证结果。

状态：2026-12-27 · 本地模拟可运行 · 正式团队产品 No-Go

## 已实际实现

| 能力 | 当前实现 | 证据 |
|---|---|---|
| 产品入口 | `fow_app.py` 启动 pywebview；`--browser` 和 `--no-browser` 可作为本机调试入口 | [fow_app.py](../fow_app.py) |
| 合同 | 固定内置 Attention · BF16 · 1024×1024 模拟负载；目标、预算和 digest 冻结 | [runtime.py](../fow/runtime.py)、[domain.py](../fow/domain.py) |
| Doctor | 产生环境和基线记录；检查 profile、binding、revision、workload、数值状态和延迟 | [pallas.py](../fow/adapters/pallas.py) |
| 搜索 | 内置候选、外部 JSON 候选、失败记录、基于最快通过配置和失败邻域的多轮反馈 | [search.py](../fow/search.py)、[runtime.py](../fow/runtime.py) |
| 复测 | 服务端按候选 digest、合同 digest、profile、模拟标识、指标和目标比率判定 | [runtime.py](../fow/runtime.py) |
| 人工动作 | 只有当前 Work 的复测 winner 能确认；审批过期、确认人不一致、重复归档会拒绝 | [store.py](../fow/store.py) |
| 经验 | 仅写入 `simulated` 经验，按 profile / binding / revision / workload / paths 精确匹配作为下一次模拟的起点 | [search.py](../fow/search.py) |
| 模型入口 | 手动粘贴严格 JSON；`--ollama-model` 只请求本机 `127.0.0.1:11434/api/chat`，模型只提案，不执行代码或提供测量 | [search.py](../fow/search.py)、[app.js](../fow/web/app.js) |
| WebView | 新建 Work、取消表单、冻结、基线、搜索、失败候选、复测、确认、归档、经验复用、未达标阻断、重启恢复均由真实 Windows WebView 驱动 | [run_webview.py](../tests/run_webview.py) |

## 明确不可用

- 没有 JAX/Pallas/TPU harness；`pallas-sim-v2` 不执行 kernel。
- 没有实测的模型推理记录、代码 patch 生成、真实 compile/correctness/benchmark receipt。
- 没有 Team Service、登录、成员权限、远程 Agent Bridge、并行 worker、lease 或断线恢复。
- 没有真实 Apply。当前“归档”只把模拟配置写入经验库，不修改仓库，不能用作优化已应用的证明。
- 没有把 Codex、Claude 或 GitHub/GitHub Copilot 账号自动接入 FOW；Ollama 是本机可选提案接口。
- 便携 EXE 不是安装器，不能替换旧的 `setup.exe`。

## 旧版评审的反例现在怎样处理

两次独立评审的对象分别是[修改前的 `fow_v2` 快照复现记录](review/execution-before.md)和修订前的 RFC-0000–0008。以下是整改后的本机复验，不是评审人对新版本的重新批准。[规格审查原件](0010-spec-review.md) 保留了当时的判断。

| 原阻断 | 当前结果 | 仍未解决 |
|---|---|---|
| 没改代码却显示 Apply 完成 | 删除 Apply 入口；旧路由返回 404，确认仅到 `archived` | 真实变更、回检、撤销和崩溃核对 |
| 填写 TPU 名称就能显示 ready | 本机合同只接受内置负载。基线 10 ms 来自公式，复测为同一公式加 0.03 ms | 真实设备、独立执行者、配对噪声 |
| 非最佳候选或跨 Work 确认；未达标仍可批准 | 校验归属、摘要、模拟标志、状态、目标；错误结果没有确认入口 | 本机固定 `local-user` 不是用户认证，`unsigned-simulation` 不是数字签名 |
| 经验串用、预算漂移 | 只接收相同模拟条件的历史候选，仍重测；1/8/24 次边界和重复建议已测试 | 没有跨设备迁移、先验校准或 B-Comp |
| 异常遗留半条记录 | 同步模拟命令使用 SQLite 事务，异常整体回滚；并发启动只成功一次 | 不是每次试验都能断点续跑，尚无租约、分布式任务恢复 |

[操作手册](../README.md) 给出直接运行及提案格式。桌面实测使用临时库：第一个 Work 的外部参数 `256/4/1` 模拟编译失败，第二轮 #5 `256/2/1` 初测 7.350 ms、复测 7.380 ms，通过 9 ms 的目标。第二个 Work 命中历史但目标为 5 ms，最终未达标。两次启动后仍能看到一条已归档和一条未达标。所有数值只测试控制逻辑。

## 截图

这些是 2026-12-27 由新 EXE 的真实 Windows WebView 生成的截图；数值来自确定性模拟，不是 TPU 性能：

- [新建 Work](screenshots/01-create.png)
- [冻结合同](screenshots/02-contract.png)
- [模型提案入口](screenshots/03-model.png)
- [候选、失败和复测](screenshots/04-trials.png)
- [模拟经验库](screenshots/05-library.png)
- [目标未达标](screenshots/06-no-winner.png)
- [本机运行概览](screenshots/07-runtime.png)
- [重启后恢复](screenshots/08-restart.png)

## 严格验收记录

- `python -m pytest -q` → **42 passed**。见 [核心流程](../tests/test_core.py)、[HTTP](../tests/test_http.py)、[反例与边界](../tests/test_simulation_gates.py)。Ollama 仅模拟了 HTTP 连接，未向模型发请求。
- `python -m ruff check fow fow_app.py tests packaging/windows/build.py` → 通过。
- `python -m ruff format --check fow fow_app.py tests packaging/windows/build.py` → 通过。
- `python -X utf8 tests/run_webview.py --exe packaging/dist/windows/frame-our-work.exe --screenshots RFC/screenshots` → **PASS**。
- EXE SHA-256：`4E0B17DBFC92F52084654AEC11BDFCAD11EC22290D54BDF702D45C346B2944B1`。

评审最终为 **No-Go**。下一条生产主线不是 Provider UI，而是登记一个真实 Pallas workload 和执行 profile，先拿到可信 baseline / correctness / benchmark receipt，再把 Trial worker、经验条件和 review-ref Apply 接上。没有这组证据，不能把当前模拟结果称为模型优化或 TPU 优化。
