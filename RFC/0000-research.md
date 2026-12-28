# RFC-0000：调研结论与设计取舍

状态：设计取舍。论文、源码和实验范围见 [0009](0009-infrarsi-deep-dive.md)。

## 1. 调研对象

本次设计参考：

- [InfraRSI 论文](https://arxiv.org/pdf/2611.11558)
- [InfraRSI 源码](https://github.com/TokenRhythm/InfraRSI)
- [InfraRSI INTERFACES.md](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md)
- [OpenHands](https://github.com/All-Hands-AI/OpenHands)
- [LangGraph durable execution](https://docs.langchain.com/oss/python/langgraph/durable-execution)
- [Optuna studies and trials](https://optuna.readthedocs.io/en/stable/tutorial/10_key_features/001_first.html)
- [Temporal workflows](https://docs.temporal.io/workflows)

## 2. 关键结论

### 2.1 InfraRSI：合同、测量和经验比图画布更重要

论文的五阶段是 `init → doctor → run → report → apply`。`run` 内部有预算、候选去重、时间和内存建模、先验更新、失败归因、组合探索、独立配对复测及有选择的经验写回。`apply` 默认展示差异，和团队审批不是一回事。

FOW 要保留两条反馈路径：本次试验的可归因结果影响下一次选择；跨 Work 的经验按适用条件进入先验。先用 Pallas 的独立测量程序确认数据可靠，再实验移植组合搜索。模型可以提出候选，不决定自己的成绩。

下列项目是设计参照，不是 InfraRSI 的依赖或 FOW 的现有实现。

### 2.2 OpenHands：外部 Agent 应通过运行时和事件协议接入

OpenHands 的价值不在于复制其 UI，而在于它把 Agent、工具、工作区和事件流分层。FOW 应允许本地 Codex、Claude 或其他 Agent 通过 Bridge 领取限定的提案请求、读取合同片段、上传候选和待验证材料，而不是把用户强迫到 FOW 的 Provider 配置页面里。

### 2.3 LangGraph：持久化执行和人工介入必须是运行时能力

LangGraph 的 durable execution 说明：长任务需要 checkpoint、可恢复执行、暂停后继续和 human-in-the-loop。FOW 的 Work、Trial 和 Approval 状态必须落在服务端 / 本地持久化 Store 中，不能只保存在 WebView 内存或一次 HTTP 请求里。

### 2.4 Optuna：Candidate / Trial / Study 是更合适的抽象

Optuna 把一个搜索任务组织为 Study，把每次候选尝试记录为 Trial，并让 sampler / pruner 根据历史结果决定后续搜索。FOW 可以借用这个抽象：Work 是 Study，Candidate 是建议方案，Trial 是候选评测任务，Attempt 是实际执行，Search Controller 是 sampler / pruner 的团队版，并且额外包含代码 patch、Evidence、Approval 和人工协作。

### 2.5 Temporal：执行图和运行历史必须分开

Temporal 的 durable workflow 思路表明：确定性 workflow 定义、活动执行、重试和事件历史不能混为一个普通 DAG。FOW 需要把 `WorkflowRevision`、`TrialAttempt` 和 `AuditEvent` 分开保存，以支持重启、重试、取消、超时和追责。

## 3. 取舍

| 方案 | 采用方式 |
|---|---|
| 普通 DAG canvas | 不作为核心；只做 Work 的执行可视化 |
| Agent Node marketplace | 暂不做；经验和 adapter 优先 |
| Provider configuration | 移到 ExecutionPolicy；不做首屏入口 |
| 本地单机 runner | 作为开发执行器；数据模型从第一天按团队 scope 设计 |
| 黑盒 LLM 搜索 | 不采用；每个候选必须有 Contract、Trial、Receipt |
| 经验库 | 一等对象；必须带适用条件和失败边界 |
| 业务泛化 | 先做 Pallas Adapter，再扩展 Adapter 接口 |

## 4. FOW 与 InfraRSI 的边界

InfraRSI 优化训练基础设施，目标是更快训练并保持训练质量；FOW 是团队协作系统，目标是让一个复杂优化目标得到可执行、可观测、可验证和可批准的结果。

FOW 的目标流程额外增加团队审批、写入回检和已应用经验，实际设计为：

```text
冻结合同 → 基线 → [提案 → 测量 → 归因 → 调整]* → 配对复测 → 人工批准 → 写入与回检 → 已应用经验
```

FOW 不复制：

- 训练专用的特征与 GPU 内存假设（时间和删失资源模型需在 TPU 重新验证）；
- Megatron 进程布局；
- GPU 专用的数据管道；
- 论文中的训练不变量集合；
- 单机命令行作为唯一交互方式。

## 5. 研究后的产品判断

FOW 最有价值的差异不是“比 Codex 多一个聊天框”，而是：

> 把一个人或一个 Agent 的局部优化工作，变成全团队可见、可比较、可复用、可审批的持续优化 Campaign。

因此产品主屏必须围绕 Active Campaign、候选 Trial、Evidence、Approval、Team Presence 和 Experience 展开，而不是围绕 Provider、Session 和 Settings 展开。

## 6. 评审后的硬约束

本 RFC 的产品叙事必须服从 [RFC-0007](./0007-pallas-domain-protocol.md) 和 [RFC-0008](./0008-execution-isolation-and-release-gate.md)：第一版不实现通用 DAG 引擎，不允许任意 Agent / Provider / shell / host 进入领域模型；Pallas Execution Profile、可信 Receipt、SearchDecision 和 ApplyOperation 是不可绕过的协议边界。
