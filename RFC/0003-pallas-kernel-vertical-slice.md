# RFC-0003：Pallas Kernel 优化垂直切片

状态：真实 Pallas 适配目标，尚无设备证据。

## 1. 目标

用 Pallas Kernel 优化作为 FOW v2 的第一条业务链路，证明系统能够在真实硬件 / 编译 / benchmark 约束下持续搜索，而不是只生成代码。

## 2. 任务输入

用户输入：

```text
优化 <repository>/<kernel>：在 <hardware> 上降低 <metric>，精度不能下降。
```

用户选择团队登记的仓库和工作负载，描述目标。服务端从 RepositoryBinding 和版本化的执行配置解析 revision、可修改区域、Kernel 入口、输入及独立评测程序，不接受客户端的主机、命令或文件系统路径。信息不完整时停留在草案。

首个试点选 Attention forward。清单逐例指定 Q/K/V 的 batch、序列长度、Q/KV 头数、head dimension、布局、输入与累加 dtype、输出与可选 LSE、因果 mask、尾块、随机种子和参考实现。先用相同输入验证一个固定负载，再扩展长短序列及非整块边界。桌面上的 1024 × 1024 是模拟标签，不是这份真实清单。

## 3. Doctor 插件

Pallas Adapter 负责：

1. 检查 git revision / dirty state；
2. 检查 Python、JAX、Pallas、TPU runtime；
3. 检查 workload manifest；
4. 编译并运行 baseline；
5. 做 warmup 和稳定计时；
6. 记录 latency、throughput、memory、compile time；
7. 记录数值基准和容忍度；
8. 生成 baseline receipt。

## 4. Candidate 生成

按风险分阶段开放候选（来源和变更类型分开）：

1. `config_candidate`：tile、block、pipeline、prefetch 等参数；
2. `patch_candidate`：Agent 生成的最小代码 patch。

历史经验、个人 Agent 和内置搜索器都是提案来源。历史配置仍是 `config_candidate`，保留 `source_experience_ids` 并重新评测。先做配置，再开放代码变更。

每个候选都必须带 `candidate_id`、`contract_digest`、`source_experience_ids`、`config_or_patch`、`expected_effect`、`risk` 和 `estimated_cost`。

## 5. 试验执行

Trial Executor 只接受 Contract 允许的命令和路径。每次 Trial 生成：

```text
request.json
stdout.log
stderr.log
compile.json
benchmark.json
correctness.json
failure.json (when failed)
receipt.json
```

远程 TPU 执行使用 lease，禁止触碰非当前 Work 的进程。所有结果在服务端落库前进行 digest 校验。

## 6. 评价

默认评价顺序：

```text
可编译
  AND 正确性通过
  AND Contract 不变量通过
  AND 达到合同目标且复测收益超过配对噪声
  AND 资源预算未超
```

优化目标可以是多目标，但最终晋级必须保留每个原始指标，不能只保存一个分数。

## 7. 经验库检索

按环境、观测、效果分层保存。环境包括 TPU 型号、主机及每台芯片数、互联、拓扑、分片布局、JAX / 编译器 / 运行时版本、仓库版本、内存限制和输入清单；观测绑定参考配置、执行记录、成本和噪声；效果说明执行了什么变更、何处获益或退化。

先筛选环境兼容性，再按信号是否高于噪声、证据等级和环境距离排序。`covered` 可提出起始配置，`partial` 仅提示方向，`null` 表示没有可靠的可读效果，`unobserved` 表示没有相应观测。依赖通信的策略必须另校验拓扑；当前实测优先。失败的可迁移条件见 [0002](0002-work-contract-and-runtime.md)。

检索结果必须展示经验来源 Work、适用条件、已验证指标、失败边界、与当前 Contract 的差异以及是否需要重新验证。历史经验默认是 starting point，不是答案。

## 8. Pallas 第一版完成定义

一个完整 Work 至少要展示：Contract、Doctor 报告、baseline 和候选对比、各轮 Trial、失败原因和成本、best candidate 的独立复测、Approval、apply 前后 revision、新增 Experience，以及团队成员和 Agent 占用状态。

## 9. 评审后的垂直切片门槛

Pallas Adapter 不能直接接收任意命令、路径或主机。必须使用管理员登记的 RepositoryBinding 和版本化 PallasExecutionProfile；baseline、Trial 和 Verify 使用独立 workspace；未登记 harness 产生的结果只能进入 `UntrustedEvidence`，不能推进候选或审批。
