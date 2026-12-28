# RFC-0002：从目标到可重复的搜索

状态：团队版设计。本地模拟的实际字段和行为见 [0011](0011-implementation-and-acceptance.md)，不与本页的生产合同混用。

## 1. 什么时候冻结？

草案阶段只收集意图。例：在团队的 Attention 基准上，把稳态延迟降低至少 10%，输出精度不能放宽。需求对齐要问清设备、输入、统计窗口、误差标准和预算；没有可验证指标就留在草案。服务端从已登记资源解析固定版本，用户确认后冻结 `ContractSpec`，**之后才运行 Doctor**。

下面是 FOW 团队策略示例，不是论文默认参数，也不是当前应用可导入的配置。摘要用占位值表示。

```yaml
contract_version: 2
work_id: W-example
objective: 降低 Attention 稳态延迟
repository_binding_id: team-pallas
base_revision: <resolved-git-commit>
pallas_execution_profile_id: attention-v6e-v1
profile_digest: <immutable-profile-sha256>
workload_manifest_digest: <fixed-input-and-reference-sha256>
invariant_set: attention-forward-bf16-v1
allowed_mutations: [attention_tile, pipeline_depth, prefetch_distance]
metric_predicate:
  name: latencyMs
  direction: minimize
  max_candidate_to_reference_ratio: 0.90
  noise_policy: fresh_paired_v1
budget_reservation:
  max_search_trials: 16
  max_parallel_trials: 1
  max_verification_pairs: 3
  max_wall_minutes: 120
  max_model_tokens: 40000
approval_policy: other_team_approver_review_ref_v1
```

冻结的是**评什么、怎么评、允许改什么**。计算规范序列化后的 `contract_digest`，不把摘要本身放进摘要输入。设备实况、基线计时、误差和噪声样本此时还不存在。Doctor 在独立记录中引用 `contract_digest`，产生 `EnvironmentReceipt`、`BaselineReceipt`；执行绑定再引用两份记录的摘要。不回填合同，不用不同硬件替代原设备。变更目标、预算或负载要创建新 Work，并引用原 Work。

## 2. 服务端状态与决策

```text
DRAFT → CONTRACT_FROZEN → DOCTORING → BASELINE_READY
  → SEARCHING（提案 → 准入 → Trial → 观测 → 下一轮）
  → VERIFYING → WAITING_APPROVAL → APPLYING → COMPLETED
```

- Doctor 失败进入 `BLOCKED`，修复环境后为同一合同生成新尝试；过期结果不能推进状态。
- 搜索预算耗尽、无新配置、停止策略触发时，停止提案并汇总候选。没有合格者或复测全部失败进入 `NO_WINNER`，保留参考实现。用户取消进入 `CANCELLED`，基础设施不可用不归为候选失败。
- 从可比较的合格候选中按稳定窗口时间排序。依次在新执行环境中配对重跑基线和候选；每对使用同一设备条件。数值、目标和噪声任一不通过就尝试下一名，直至复测预算用完。[判定示例](0009-infrarsi-deep-dive.md#1-一个跑得更快的候选为什么还不能交付)
- `report` 是记录的投影，不改变结果。列出失败、淘汰、未验证、成本和原始依据。复测成功才申请人工审批；批准对象是确切的候选、复测记录和目标快照，客户端不自行重选。
- 只有目标 review ref 确已更新且变更后检查通过才可 `COMPLETED`。写入结果不明进入 `APPLY_UNKNOWN`，按 [0007](0007-pallas-domain-protocol.md) 核对，不能重复写入。团队版没有「仅归档即完成」。

## 3. SearchPolicy：为什么试下一组

目标策略借鉴 [InfraRSI §4](0009-infrarsi-deep-dive.md)，先建立能审计的串行对照组，再逐个验证复杂策略。每次读取固定合同、已提交观测、经验来源与预算余额：

1. 选择相容经验、不同高影响参数的模型建议和随机合法配置作为起点；缺失的来源显式记录，不能伪装成命中。保存模型版本、原始提案、策略版本和随机种子。
2. 以规范化完整配置、补丁栈、代码基线、负载和执行环境生成签名，区别于包含实例 ID 的记录摘要。执行前检验变更边界、冲突、已访问签名及预算。重复不消耗完整试验名额；已执行的失败计入成本。
3. `Candidate` 是不可变建议，`Trial` 是该候选的一次评测任务，`TrialAttempt` 是一次具体执行。超时、重试各有独立 generation、租约、成本和原始记录；迟到的旧结果只供审计。
4. 用有效时间更新全局对数增益模型；将带证据的资源峰值、OOM 下界和抖动区间分开记录。编译约束、精度失败和调度故障分开处理。若没有可靠证据就不更新相应模型。
5. 先尝试有依据的互补设置，再对高不确定性的重要参数反向探测、修订先验。停滞时扩大重要参数的变化范围；启用代码变更后，补丁组合也必须重新评测。每一轮记录 [SearchDecision](0007-pallas-domain-protocol.md)。

默认每次观测后更新一次搜索。并发是 FOW 的后续扩展：一代开始时冻结模型、先验与噪声快照，并原子预留该代预算。各 Trial 结果到达即持久化和显示；这一代全部结束或明确失效之后，才按固定顺序更新策略并发出下一代。其他 Work 不受阻塞。参考、探测、完整搜索、复测、剖析、模型调用分账，全都受总资源上限约束。

## 4. 跨 Work 学习

同一 Work 内的失败可以改变下一轮，不代表可以改变全团队的策略。

| 记录 | 何时可用 |
|---|---|
| 原始观测 / 未归因故障 | 当前 Work 查看和计费；主机断线不代表参数不可用 |
| 已归因约束 | 附环境、原始记录与复现次数，例如相同编译器和形状下可重现的 VMEM 下界 |
| 可迁移先验 | 来源可查、适用条件匹配的建议，仍须当前环境重新测量 |
| 已应用经验 | 通过复测、经审批写入且回检通过；绑定实际 revision、补丁与全部记录，允许撤销 |

个人 Agent 只能建议参数、补丁或补充材料。测量程序提供证据，Team Service 根据合同裁决。模拟经验不进入以上生产集合。
