# RFC-0007：Pallas Domain Protocol

状态：Proposed / release-blocking

## 1. 领域边界

FOW v2 的第一版不是 Generic Agent Workflow Engine，而是 Pallas Kernel Optimization System。所有能推进 Work 生命周期的对象都必须落在 Pallas capability boundary 内。

首个团队版本允许的能力：

- Pallas / JAX / TPU 环境检查；
- 已登记仓库和固定 revision；
- 已登记的 benchmark / correctness / compile harness；
- kernel 配置候选；
- 受控 patch candidate；
- benchmark、correctness、compile、profile receipt；
- 独立复测、审批和 review ref apply。

首个团队版本不允许：

- 任意 shell 字符串；
- 客户端任意本地路径；
- 调用者自选执行主机；
- 未登记的 benchmark harness；
- 任意 graph node / edge；
- 以“Agent 说完成”为权威结果；
- 直接修改主分支或任意工作区。

## 2. ContractDraft 与 ContractSpec

`ContractDraft` 允许用户和对齐 Agent 讨论目标；`ContractSpec` 是服务器签发的不可变快照。

```text
ContractDraft
  ↓ server validates capability and permissions
ContractSpec
  ├── contract_digest
  ├── repository_binding_id
  ├── base_revision
  ├── pallas_execution_profile_id
  ├── workload_manifest_digest
  ├── invariant_set
  ├── metric_predicate
  ├── budget_reservation
  ├── allowed_mutations
  └── approval_policy
```

ContractSpec 生成后，客户端不能直接改变其 revision、workload、metric、budget、允许路径或执行 profile。修改必须创建新的 ContractDraft 和新的 ContractSpec。

## 3. PallasExecutionProfile

Execution Profile 是管理员登记的版本化 harness，而不是普通配置对象：

```yaml
profile_id: pallas-v6e-benchmark-v1
revision: sha256:...
entrypoints:
  compile: compile_harness
  correctness: correctness_harness
  benchmark: benchmark_harness
  profile: profiler_harness
isolation_backend: disposable_worker_v1
network: denied
allowed_artifacts:
  - benchmark.json
  - correctness.json
  - compile.json
  - profile.json
receipt_signer: harness-key-01
```

只有 Profile 自己的 harness 能签发推进状态机的 `MeasurementReceipt` 或 `VerificationReceipt`。

## 4. Candidate admission

Candidate 必须由服务器 canonicalize 并计算 digest。候选提交后不可原地修改。

```text
CandidateSpec
  ├── candidate_digest
  ├── contract_digest
  ├── source_experience_ids
  ├── patch_artifact_digest or config_digest
  ├── expected_effect
  ├── risk
  └── estimated_cost
```

Search Controller 通过 `SearchDecision` 记录每次候选选择：

```text
SearchDecision
  ├── search_generation
  ├── input_receipt_digests
  ├── rejected_candidates
  ├── selected_candidates
  ├── budget_before / budget_after
  ├── policy_version
  └── rationale
```

任何搜索结果都必须能从 Contract、Receipt 和 SearchDecision 重放，不能依赖不可追踪的 LLM 内存。

## 5. Attempt 与 Receipt

`Trial` 是候选评测任务；`TrialAttempt` 是一次具体执行。每个 Attempt 有独立：

- disposable workspace；
- execution binding；
- lease；
- generation；
- fence token；
- stdout/stderr；
- artifact manifest；
- receipt。

Receipt 分为：

- `UntrustedEvidence`：外部 Agent 或本地工具上传的辅助材料；
- `MeasurementReceipt`：已登记 harness 生成并签名的测量结果；
- `VerificationReceipt`：独立 workspace、独立 attempt 生成的验证结果。

只有可信测量可进入候选排序；只有独立验证通过后才可发起 Approval。普通 digest 或外部 Agent 签名不能自动变成可信测量。

## 6. 评价谓词

评价必须是确定性的服务器函数：

```text
compile_passed
AND correctness_passed
AND invariants_passed
AND metric_predicate_passed
AND budget_not_exceeded
```

保留全部原始指标；禁止把指标压缩成不可解释的单一分数后再批准。

### 6.1 Pallas 验证矩阵（目标协议，尚未在硬件执行）

以下按 [原文附录 A、表 8](https://arxiv.org/pdf/2611.11558v1#page=22) 的检查意图移植，不沿用训练任务的 loss、梯度阈值。每项存 `check_id / rule_version / source_digest / measured / expected / verdict / failure_class`。受控 harness 对原始材料和执行绑定签名；独立 verifier 从材料重新计算，不直接信任候选返回的布尔值。必需项缺证据为 `unchecked`，阻止晋级。条件项只有在冻结时明确不适用才允许 `not_applicable`；执行中不能改为可选。

| 上游检查意图 | Pallas 证据 → 重算判定 | 适用 / 失败类别 |
|---|---|---|
| 1 completes | 编译与执行退出记录、同步次数 → 全部完成且未超时 | 必需 / 执行失败 |
| 2 no_errors | 编译日志、运行时错误、输出有限性 → 无未处理错误、NaN/Inf | 必需 / 编译、运行或数值错误 |
| 3 memory_cap | 编译器 VMEM 报告与设备 HBM 峰值分别对照设定上限 | 合同约束的每类资源必需 / 资源超限 |
| 4 same_workload | 实际输入输出签名与 manifest 比对 shape、序列长度、布局、mask、分片 | 必需 / 负载漂移 |
| 5 same_data | 只读输入、seed、样本顺序的摘要与参考逐例匹配 | 必需 / 输入漂移 |
| 6 same_model | 比对算子语义、缩放因子、参数、输出集合与参考实现标识 | 必需 / 语义漂移 |
| 7 frozen_files | 重算 golden、harness、测试和不可变文件摘要，检查实际变更范围 | 必需 / 越界修改 |
| 8 optimizer_steps | 改为实际执行的调用、warmup、窗口次数；逐次确认结果已物化 | 必需 / 少跑、跳算 |
| 9 loss_within_tolerance | 独立参考输出逐元素比较，按 profile 计算误差和最差位置；声明 LSE 时同时验证 | 必需 / 精度退化 |
| 10 grad_norm_within_tol | 对声明反向传播的工作负载比较 dQ/dK/dV 等指定输出 | 反向任务 / 梯度错误 |
| 11 eval_matches | 独立保留样本及长短序列、边界 mask，对照未参与搜索的参考 | 配置验证集时 / 泛化失败 |
| 12 precision | 从实际输入、计算配置与输出核对 dtype、累加与允许的精度策略 | FOW 设为必需 / 精度路径漂移 |
| 13 timing_consistent | 设备同步后用独立时钟重算窗口，与报告对照；冷编译另列 | 必需 / 计时无效 |
| 14 speed_reproduces | 新基线与候选配对，重算目标比率和校准噪声门槛，二者都须通过 | 晋级必需 / 收益未复现 |
| 15 resume_continues | 有状态任务核对重载后输出和状态连续性；纯前向无状态时标不适用 | 有状态任务 / 状态漂移 |
| 16 user_tests | 按登记的测试集摘要复跑，逐项核对退出状态与数量 | 已配置测试 / 回归 |

执行绑定至少包含 `team_id, work_id, contract_digest, repository_tree, profile_digest, workload_digest, environment_digest, attempt_id, generation, lease_id, workspace_id, artifact_manifest_digest`。收据绑定上述事实及具体配置/补丁摘要，未知签发者或不匹配的尝试不推进状态。重试分配新尝试，旧结果只供审计。

## 7. ApplyOperation

首个团队版本只允许向专用 review ref 应用验证过的 patch，不直接改默认分支。

```text
Approval
  ↓ binds contract + candidate + verification + target snapshot
ApplyOperation
  ├── expected_head
  ├── expected_worktree_snapshot
  ├── candidate_digest
  ├── verification_receipt_digest
  ├── approval_id
  └── operation_generation
```

Apply 使用 CAS 检查 target snapshot。目标发生变化时返回 stale，不自动重试。文件变更和历史记录之间通过 `pending → applying → applied / failed / unknown` 状态机和启动 reconcile 处理崩溃窗口。

### 7.1 崩溃时如何判断有没有写入

1. 操作前固定 `expected_head`、预期新提交及树摘要、目标 review ref、审批过期时间和操作者。对 `(team, work, candidate, target, generation)` 唯一建账。只有有效的另一位授权审批者确认该组摘要后，才可进入 `applying`。
2. 在独立 checkout 验证 diff 和允许路径、回检编译/正确性/性能，再按旧 HEAD 条件更新 review ref。两个 Work 竞争同一旧 HEAD 时只允许一个成功。写入后从实际新 HEAD 复核树与原始变更一致，按合同重新执行编译、正确性和基准，记录实际新 HEAD 与回检证据；不把 Git 操作和数据库事务当成同一原子操作。
3. 写入前后中断均先进入 `unknown`。恢复时只读核对：目标为预期新提交且具备完整回检证据，补记 `applied`；仍是旧提交且能证明未写入，标记 `failed/not_written`，重新申请授权；其他情况保留 `unknown` 交人工处理，禁止盲重放。
4. 需要撤销时创建新的审查变更，绑定当前目标快照，不强制回退共享分支。只有实际应用且回检通过的版本进入已应用经验；撤销要同步撤回其推荐资格。
