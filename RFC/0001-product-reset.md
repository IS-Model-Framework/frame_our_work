# RFC-0001：产品重置与目标边界

状态：团队产品目标。可运行范围见 [0011](0011-implementation-and-acceptance.md)。

## 1. 产品定义

Frame Our Work 是一个面向团队的持续优化工作系统：团队提出一个目标，系统将目标编译成可执行的 Work Contract，检查环境和基线，生成并执行多个候选方案，记录测量和失败，持续调整搜索方向，独立验证最佳候选，经人工确认后应用，并把验证过的经验沉淀到团队 Experience Library。

核心循环：

```text
用户目标
  ↓
Work Contract
  ↓
Doctor / Baseline
  ↓
候选生成与执行
  ↓
测量、失败归因、成本记录
  ↓
调整策略，预算允许且有新候选时返回「候选生成与执行」
  ↓ 搜索结束
独立复测 ── 无合格结果 → 保留基线，结束
  ↓
人工批准
  ↓
应用变更
  ↓
Experience Library
```

这个方向直接吸收 InfraRSI 的 `init → doctor → run → report → apply` 生命周期、固定任务合同、候选试验、验证门和跨任务经验复用；不复制其训练专用的性能模型和基础设施实现。

## 2. 不是要做什么

FOW v2 不再把以下内容作为第一优先级：

- Provider 管理中心；
- 个人 Session 聊天应用；
- 任意业务的通用 Workflow Builder；
- 只展示方框和连线的 DAG 画布；
- 让用户手动配置所有 Agent、Model、Provider；
- 只根据 Agent 自述判断任务成功；
- 个人本地状态与团队状态分裂的桌面工具。

Provider、Model、Agent 是执行资源，隐藏在运行策略和团队配置后面；用户首先面对的是目标、合同、候选、证据和验收。

## 3. 第一条垂直产品

第一版只锚定：

> 对 Pallas Kernel / TPU Kernel 工作进行有约束的自动优化、测量、验证和应用。

FOW 用户目标示例（不是论文结果或已测收益）：

> 在 TPU v6e 上优化 FlashAttention，不降低数值精度，把稳定延迟降低至少 10%，保留输入/输出合同和测试行为不变。

第一版必须能完成：

1. 创建目标并生成 Contract；
2. 检查仓库、提交、Python/JAX/TPU、依赖和工作区；
3. 执行基线并保存 baseline receipt；
4. 生成多个候选配置或代码 patch；
5. 先完成串行反馈；跨 Work 可以独立推进，单 Work 的并行试验另行验收；
6. 记录 latency、throughput、memory、numerical error、失败原因和资源成本；
7. 独立复测最佳候选；
8. 产生审批卡片；
9. 经批准后应用 patch 或生成可合并分支；
10. 将结果写入 Experience Library；
11. 团队面板可观察所有 Work、Trial、成员和资源状态。

## 4. 动态 Graph 的正确定位

Graph 仍然存在，但它不是产品核心名词，也不是用户需要手工搭建的画布。

- `Workflow Definition`：编译出的有向无环执行计划；
- `Trial Graph`：由多个候选方案、验证节点和依赖组成的执行图；
- `Run Event Log`：记录失败、重试、重新规划、人工干预和版本变化；
- `Experience Library`：跨 Work 复用已验证的设置、失败模式和适用条件。

这四者不能混成一个“Node 图”。执行图可以有多个版本，但每个版本的 Contract 和 Trial 仍需可追溯。

## 5. 成功标准

FOW v2 的成功不是“能创建一个节点”或“能跑一次 Agent”，而是：

> 团队可以提出一个真实 Kernel 优化目标，系统能在不被用户手动照看的情况下完成若干候选尝试，给出可复现的测量证据，明确解释失败和成本，独立验证最佳结果，并在批准后安全应用。

## 6. 评审后的产品边界

首个团队版本的 `Work Campaign` 是 bounded Pallas optimization Work，不承诺一开始支持任意业务的持续自治 Campaign。`Workflow Definition` 和 `Trial Graph` 只能作为服务器内部的受限 `OptimizationPlanRevision`，客户端不能创建任意节点或边。Provider、Agent 只能是 capability implementation，不是领域参与者。
