# 0014 · 从 Flex 提案到真机复测

2026-12-27 · Windows 桌面版 0.7.0

**先看一个能影响决策的例子。** 历史 Job 1726 切换 `predicated_dispatch` 后，固定 16 组的 Host 端到端时间缩短了 0.262 ms，但 TPU 主核总时间反而增加了 0.000620 ms。把 Host 当作 kernel 用时，会错误地给这个改动记功。因此，任务按同一作业内的主核总时间比选优，Host 只作对照。

[监控截图](screenshots/0.7/monitor.png) · [逐组复算结果及原件摘要](screenshots/0.7/job-1726.json) · [操作步骤](../README.md)

## 1. 用户设定目标，模型只选候选

一个 Work 对应一个固定负载和一条实验分支。新建时填目标、最低降幅、试验次数，分别给 `initial`、`feedback` 选择模型或内置策略。固定分组模板把 `dma_heads`、`q_compute_heads`、`kv_compute_heads` 联动为一个参数 `heads`。基线为 16，候选为 12、8、4、6、3、2、1。人工选本轮分组时不调用模型。当前还不能让模型重写任意 Python kernel。

首轮提案只使用负载和目标；后续提案同时带上已试配置、测量值、相对加速或失败原因。每次从返回的 1–3 个建议里选第一组未测的合法值。没选模型时按合同中列出的顺序取下一组。若模型失败，记录失败与服务端返回的用量，停下来供用户处理。不会把模型文本当作命令执行。

[Providers](../fow/providers.py) 读取 CC Switch 的 Codex `modelCatalog.models` 和默认项、个人接口或 CLI 目录。冻结模型 ID、来源 ID 和协议/地址指纹，不保存 Key。个人 API 仅在进程中保留，CC Switch 按调用读取。自动调用由本机把结果绑定到发出请求的合同与版本；外部复制粘贴的提案仍必须带正确的合同摘要。模型输出不决定精度或成绩。Token 是服务端 `usage` 或 CLI 的完成事件，缓存计入输入，不能重复相加；缺失显示 `—`。只统计 FOW 发起的自动提案，不读取用户其他工作区的消费。

[可选模型](screenshots/0.7/models.png) · [账号入口](screenshots/0.7/account.png) · [新建 Flex Work](screenshots/0.7/flex.png) · [用量账本](screenshots/0.7/usage.png)

## 2. 准备、提交、核对和写入是四个动作

| 动作 | 执行边界和证据 |
|---|---|
| 准备 | [Workspace](../fow/packed/workspace.py) 从 `perf/flex@9779d7de0cafdf773078479beb46c9e6aba8f179` 创建 `fow/<work_id>` 和 Git worktree。`git archive` 只取该提交的 `pallas_kernels`、`jax_ops`、`benchmarks`、`tools`，不拷贝当前工作树里的修改。请求、源码包、runner、XPlane 解析器和样本集有 SHA-256 清单。 |
| 提交 | 确认作业名、设备和发送源码后才调用 [WSL 桥接](../fow/packed/bridge.py)。先检查 SkyPilot API 健康、清单和任务版本。发起前在 SQLite 记录 `unknown`；成功取得唯一 ID 后改成 `queued`。如果恰好在这之间中断，按作业名查 ID，再核对名称、编号和池。不能自动重投。 |
| 同步 | 在打开的任务详情每 30 秒查询已知作业，也可手动查询。只接收本作业的 base/candidate JSON 与原始 XPlane。缺数据、摘要冲突、设备不匹配或复测输入重复时不计分。提交或同步不等于验收。远端报告失败时记录失败并消耗本次初测预算。 |
| 写入 | [Flex 控制器](../fow/packed/campaign.py) 在预算耗尽后按 `base / candidate` 最大值选优。先过目标，再用同一分组、相同环境和新的输入复测，复测也达标才显示确认按钮。只替换实验 worktree 的 `pallas_kernels/configs/flex_attention.yaml` 三项值。目标已有修改时拒绝覆盖。`exported` 表示配置已写入，未提交、未合并，也不代表合入后的性能。 |

任务库仅在本机。复测是第二个设备作业，不是另一方签发的远程证明；记录保留 `trusted=false`，没有自动晋升为团队经验。

### 本机连接

- `FOW_PALLAS_REPO`：PallasKernels 根目录。未设置时使用用户目录下的 `projects/PallasKernels`。首次准备前确认有对应本地分支。
- `FOW_RUN_ROOT`：独立实验目录，默认 `~/FrameOurWork/runs`。保留 SQLite 库和对应目录才能重启接续。实验源码在 `<work_id>/source`，每个作业的冻结包在同级的作业名目录。
- `FOW_FLEX_DOCS`：与 PallasKernels 同级的 `flex-attention-tuning`。回放读 `dump/round13-predicated-dispatch-compare-9779d7de/results`。没有这批原件时仍可建新任务。
- `FOW_FLEX_BUNDLE`：共享池可见的 `/models/…tar`，内有 `python312.tar.gz` 和 `wheels-new/`。未设置时从上述实验的 `shared.yaml` 读取包路径。需要同一 JAX 0.11.2、Pallas、libtpu 环境。
- Windows 通过 `FOW_WSL_DISTRO`（默认 Ubuntu-22.04）和 `FOW_SKY_PYTHON`（该发行版中的 SkyPilot 环境 Python 绝对路径）调用同环境的 `sky jobs launch --pool shared-v6e --num-jobs 1 --yes --detach-run`。需要能访问团队 `/tpu/jobs/{id}` 和 `/files/…` 路由的现有 SkyPilot 登录。遇到 `UNHEALTHY` 时，先在相同发行版、同一环境确认 `sky status` 可连，再点 **检查连接**。

## 3. 怎么读耗时和 Roofline

[真机 runner](../fow/packed/runner.py) 固定 B=1、Q/KV 均 96 头、S=8192、D=128、BF16、连续分段、段内 causal、四个 tile=512。每个作业先基线再候选。初测 seed 0，复测 seed 2402。对照同一作业 Q/K/V 指纹；跨初测也要求输入、环境一致。分别编译打开和关闭 LSE 的前向，检查输出、有限性、`atol=rtol=0.01`，对第 0、47、95 头的边界等采样位置做 FP32 LSE 检查，最大绝对误差不超过 0.08。只给关 LSE 的前向计时。`issued_flops` 的统计跟随该提交的 `_use_q_minor`：本负载下只有 16 头启用，其他分组按整块计。Roofline 分子始终取有效 FLOPs。

- **优化过程**：从创建到最近执行记录的墙钟时间包含等待；另列提案请求耗时、远程执行起止差。后者含准备、编译、精度检查、测量，不含排队。
- **Host**：输入就绪后，预热 5 次，逐次从调用前计到 `jax.block_until_ready` 返回，取 20 次中位数。包含同步等待，不和 TPU 时间相加。
- **TPU 主核**：[解析器](../fow/packed/trace.py) 读单个 TPU plane 的 `XLA Ops`、`flex_attention_fwd…` 事件，按执行顺序分组，每组 10 次，ps 除以 10⁹ 得 ms。历史 Job 1726 是每组 5 次。两组额外的对齐控制数据只做校验，不计入 16 组得分。HLO 或编译时长不能代替事件。
- **硬件下界**沿用 `flex-attention-tuning/roofline` 的单芯片理想口径，假定 Q、K、V 各读一次，O 写一次。每组选慢的那条资源下界，再对 16 组求和。达成率不是硬件计数器里的 MXU 利用率。

```text
F        = 4 × 96 × 128 × Σ段 s(s+1)/2
计算下界 = F / 918e9 ms
HBM 下界 = (4 × 96 × 8192 × 128 × 2) / 1.638e9 ms
组下界   = max(计算下界, HBM 下界)
达成率   = Σ组下界 / Σ组主核 P50
主核加速 = Σ基线主核 P50 / Σ候选主核 P50
```

例如 `fixture16` 受 HBM 下界约束，0.49164 ms 与候选主核 1.0854 ms 对应约 45.30%。16 组中 11 组受 HBM 约束，另外 5 组受计算约束。分组结果及汇总由 [metrics.py](../fow/packed/metrics.py) 从样本复算。

## 4. 这次测到了什么

桌面包 SHA-256：`8c1e78d8cc14267a397b4366f65c82a15565117326628828bff7cdb268432548`。

- 已在打包的 WebView2 读取 CC Switch 的 13 项目录。Flex 提案 `gpt-6-luna` 返回 12、8、6 头，首轮选 12，耗时 15.309 s，输入 3711（其中缓存 3708）、输出 68。创建分支并在 WSL 重新核对了全部 6 个文件的 SHA。已测试取消提交、退出、重开并恢复待提交状态。[准备截图（上部）](screenshots/0.7/prepared-top.png)
- 独立的 CPU Work 完成 5 个试验，首轮 `gpt-6-luna`，后续 `gpt-5.6-luna`。两次共 35.716 s，输入 7661（其中缓存 7051）、输出 413，进入待确认。[逐次用量](screenshots/0.7/usage.json)。账号入口只核对到未登录，未替用户授权。个人 API 已测试本机添加和协议适配，没有使用另一套个人 Key 做远端验收。
- 历史 Job 1726 每侧解析 90 个事件。Host 37.087458 → 36.825591 ms，主核 34.252576 → 34.253196 ms，主核加速 0.999982×；两侧理想下界均为 11.745277 ms。候选达成率 34.28958%。这是历史 predicated 对照，**不是新 12 头候选的成绩**。
- [打包版现场检查](screenshots/0.7/connectivity.png)：SkyPilot API 返回 `UNHEALTHY`。没有提交计费作业。尚缺真实提交、文件回收、换输入复测和导出的整条真机证据。离线回归用临时 Git、SQLite、构造的 XSpace 和替代的作业服务验证这些路径，包括中断核对、拒绝重复输入和拒绝错误配置，不作为性能数据。
