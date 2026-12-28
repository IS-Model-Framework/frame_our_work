# RFC-0012：InfraRSI 的责任、存储与恢复边界

## 结论

InfraRSI 的核心不是“Agent 直接改代码并宣布更快”，而是把**任务合同、候选执行、确定性校验、晋级复测、经验写回、报告和用户确认后的落盘**拆成不同责任。模型只提出候选或回答一次请求；真实数字由执行器和验证器产生；`apply` 仍是用户显式同意后的写入动作。

本文只研究固定提交 [`512f8ea784054f4ca3331d03cc6589267a4cbdf5`](https://github.com/TokenRhythm/InfraRSI/tree/512f8ea784054f4ca3331d03cc6589267a4cbdf5) 的源码、`INTERFACES.md`、相关测试和论文 §3–§5。搜索策略、候选排序和经验先验不重复 RFC-0009；这里关注权责、落盘和恢复边界。以下是 FOW 可借鉴的接口语义，不表示 FOW 已经实现。

## 1. 从 CLI / Agent request 到真实执行

### 1.1 两个入口，两个平面

| 入口 | 固定提交中的实际行为 | 主要落盘 | 权责边界 |
|---|---|---|---|
| `infrarsi run` | CLI 先为所有 job 做 manifest/LLM/strategy 预检查，再进入 `run_project`；`--resume` 进入 `resume_project`。见 [`cli/main.py#L758-L803`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/cli/main.py#L758-L803)。 | `.infrarsi/runs/<run>/` | CLI 只编排请求；任务合同、基线、搜索、晋级由 engine/flow 负责。 |
| `infrarsi agent start` | 建立 `.infrarsi/sessions/<UTC>/`，把实际运行转成后台 `optimize ... --llm ... --dry-run` 进程；后台 engine 由 `serve` 维护 heartbeat、结束状态和未答请求。见 [`agent_session.py#L376-L411`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/agent_session.py#L376-L411)、[`agent_session.py#L477-L519`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/agent_session.py#L477-L519)。 | `.infrarsi/sessions/<id>/session.json`、`engine.log`、`heartbeat`、`requests/`、`control/` | 外层 Agent 负责理解用户、派发新鲜 answerer、转交答案；engine 负责测量、搜索、验证和报告。 |
| `infrarsi dispatch` | 不是模型问答，而是 `RUN_MATRIX` 的物理作业调度：读依赖/marker/优先级，检查节点占用，获取 run-scoped lease，启动 handler 线程。见 [`cli/main.py#L1346-L1388`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/cli/main.py#L1346-L1388)、[`dispatcher.py#L59-L123`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/dispatch/dispatcher.py#L59-L123)。 | `execution/queue/state.json`、`markers.json`、`references.json`、`QUEUE_PAUSE.json` | dispatcher 决定“现在能否占哪些节点并启动哪个 handler”，不替代候选 verifier。 |

### 1.2 Agent request 是文件协议，不是执行授权

Session backend 为一次模型调用建立独立目录，写入 `request.json`、`system.txt`、`prompt.txt`、可选 `schema.json` 和 `README.md`；回答者只写 `answer.json`，engine 通过 `accepted.json` 取回。请求目录的状态由 `accepted.json`/`abandoned` 决定，返回的 JSON 会按 schema 校验，失败会留下 `rejected-N.json` 和 `feedback.txt`。见 [`session.py#L1-L29`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/agent/backends/session.py#L1-L29)、[`session.py#L142-L215`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/agent/backends/session.py#L142-L215)、[`session.py#L464-L488`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/agent/backends/session.py#L464-L488)。

一个可核验的具体例子是：一次非法结构化回答会被拒绝并写 `rejected-1.json`，第二次合格回答才进入 accepted 记录；两次回答都计入 token 成本。测试 [`test_df7_cli_reask.py#L37-L49`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/tests/cpu/agent/test_df7_cli_reask.py#L37-L49) 固定了这个边界。answerer 没有权直接改候选树、写 receipt 或宣布晋级；它只提供这一个 request 的答案。

## 2. 真实 evaluation：从候选到 receipt

### 2.1 本地/SSH project flow

`ProjectRunner.run` 先复制工作树，写入 overlay 和 knob 配置，计算 frozen 文件，再由 local/SSH executor 运行真实命令；它收集日志、signals、OOM/错误、GPU contention、phase 和 step-time，最后组装 receipt。见 [`project/runner.py#L275-L375`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/runner.py#L275-L375)、[`project/runner.py#L394-L495`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/runner.py#L394-L495)。

receipt 不是简单的 stdout 摘要：它绑定 `run_id/attempt_id/candidate_id/purpose/config/overlay`，记录 `valid`、`invalid_reasons`、step-time、phase、GPU 成本和日志尾部，并在落盘前用 `harness.signing.sign` 签名。project attempt 的原始 receipt 在该 attempt 目录；run 级别的 `result.json` 再引用候选、验证和成本。

### 2.2 dispatch/harness evaluation

真正的远端 `run_screen` 在任何 lease 或 launch 之前检查 request、numerics reference、数据 manifest、代码 digest 和 effective overlay digest；随后检查占用、写入 run 目录、启动 node wrapper/torchrun、按 heartbeat 观察、收集 signals 和 exit 记录，调用 `validate`，释放 lease 并存储最终 receipt。见 [`harness/runner.py#L127-L208`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/runner.py#L127-L208)、[`harness/runner.py#L248-L265`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/runner.py#L248-L265)、[`harness/runner.py#L268-L341`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/runner.py#L268-L341)。

`INTERFACES.md` 把存储契约写得更具体：driver 上传 `runs/<run_id>/<attempt_id>/request.json` 和 overlay；训练进程写 `heartbeat.json`、每 rank 的 `signals/*.jsonl` 和 `receipt.json`；driver 从 signals 重新推导窗口统计、对照 reference、删除 lease，并保存 `/data/infrarsi/receipts/<attempt_id>.json`。见 [`INTERFACES.md#L31-L56`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md#L31-L56)。固定的信任边界是：远端读回内容在本机验证 HMAC 前都不可信；request digest、code digest、overlay digest 和 launch ledger 一起绑定请求身份。见 [`INTERFACES.md#L117-L137`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md#L117-L137)、[`harness/runner.py#L344-L405`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/runner.py#L344-L405)。

### 2.3 Runtime receipt 的可核验例子

runtime 以每个 rank 的 signals 生成“每步最慢 rank”表、窗口均值、memory/event 汇总、signals digest 和完成前缀；缺步、重复行、时钟不一致、OOM、异常或 shape 问题会把 receipt 标成 invalid。见 [`runtime/receipt_writer.py#L146-L228`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/runtime/receipt_writer.py#L146-L228)。测试给出一个小而具体的边界：完整 30 步 receipt 才有效；只完成 29 步时，`steps_completed == 29`，同时出现 `incomplete` 和 `window` 失败，而不是凭最后几步估一个成功结果。见 [`test_receipt.py#L51-L88`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/tests/cpu/train/test_receipt.py#L51-L88)。

## 3. Promotion、report、apply 的权责链

### 3.1 Promotion 是重新测量，不是把搜索冠军直接交付

`promote` 只考虑“完整搜索中有效且快于 reference”的候选；对每个候选重新跑 reference 和 candidate 的 fresh pair。配置存在 checkpoint 时，还会执行 candidate 的 save/resume；启用 eval 时会对 reference/candidate 分别做 eval；最后跑项目测试并交给 `verifier.promotion`。只有没有 required blocking item 时才返回 `promoted`，否则保留 `tried`，最终可能是“没有候选通过”。见 [`project/flow.py#L262-L364`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L262-L364)。

因此至少有三个不同事实：

1. **screen/search observation**：候选在搜索阶段跑过；
2. **promotion evidence**：候选和 reference 在新的一组 run 中复测，且 resume/eval/tests（若配置）通过；
3. **promoted recommendation**：`result.json` 中允许后续报告和 apply 展示的候选。

dispatch 的 `lifecycle_promoted` 又加了一道绑定检查：它不信搜索的 `promoted` flag，而是重新读取 locked candidate/reference receipt，核对 numerics pairing、`request.json` 的 task/config digest 和 overlay 文件 SHA-256，确认候选确实不同于 reference 后才运行 lifecycle。见 [`dispatch/handlers.py#L351-L415`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/dispatch/handlers.py#L351-L415)。

### 3.2 Report 是落盘事实的渲染层

搜索完成后，flow 先处理 promotion、噪声和 experience write-back，再把 `outcome`、候选、晋级、成本和中断位置写入 `result.json`，最后生成 `REPORT.md`。见 [`project/flow.py#L834-L872`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L834-L872)、[`project/report.py#L1035-L1038`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/report.py#L1035-L1038)。report 不重新测量，也不授予写入权。即使 Ctrl-C 发生在 promotion 中，测试仍要求 `result.json`/`REPORT.md` 保存已完成的 promotion rows，并明确 `interrupted_during=promotion`、`promoted=None`。见 [`test_c_report.py#L135-L170`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/tests/system/test_c_report.py#L135-L170)。

### 3.3 Apply 是用户确认后的变更写入

`apply` 默认只读取 `result.json` 生成 diff 和手工步骤；`--write` 才写 config copy、mutable patch 或 const knob，`--branch` 才创建新分支。写入前会把搜索时保存的 base 与用户后续编辑做三方合并；冲突时整次不写。见 [`project/apply.py#L22-L71`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/apply.py#L22-L71)、[`project/apply.py#L93-L108`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/apply.py#L93-L108)。

具体测试中，候选把 `precision` 改成 `bf16`、把 `kernels.py` 改成 `chunks / 2`：dry-run 不改文件，`--write` 写入新的 `config.infrarsi.yaml` 和 patch，原始 config 保持不变；用户后来改了另一行时可以合并，改到同一行则拒绝写入。见 [`test_c_apply.py#L31-L100`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/tests/system/test_c_apply.py#L31-L100)。

## 4. Checkpoint 与恢复边界

### 4.1 搜索控制器 checkpoint

搜索 checkpoint 位于 `<run>/search/state/`，包含 `checkpoint.pkl`、`.prev.pkl` 和人可读的 `checkpoint.json`；保存是原子替换。每次有实际进展时保存 session（候选 config/overlay/receipt/verdict、screens、事件、模型调用、ledger）、engine（incumbent、noise、确认状态）、strategy 自身状态、随机数状态和 flow 的 reference/profile/experience 等。见 [`search/checkpoint.py#L1-L19`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/checkpoint.py#L1-L19)、[`search/checkpoint.py#L54-L99`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/checkpoint.py#L54-L99)。

恢复不是把 pickle 当成可执行环境继续用，而是由新 run 构造新的 session/engine/strategy，再把保存的 state 恢复到这些对象；live handles 由新 run 提供。代码 hash 不一致时默认拒绝，只有 `--allow-code-change` 才继续；不可恢复的 strategy 直接拒绝。见 [`project/resume.py#L95-L119`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/resume.py#L95-L119)、[`project/resume.py#L126-L164`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/resume.py#L126-L164)。

恢复默认复用保存的 reference；`--remeasure-reference` 只重新测一次 reference，并明确记录新旧比值，既有搜索结果不自动重标。见 [`project/resume.py#L57-L84`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/resume.py#L57-L84)。

### 4.2 Agent request / engine 恢复

若 engine 被替换或 resume，旧的 pending request 会被标成 `abandoned`，新的 engine 不会消费旧 answer，而是重新创建 request；这保护了 request 与当前 engine 的 prompt、schema 和预算一致。见 [`agent_session.py#L428-L451`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/agent_session.py#L428-L451)、[`session.py#L490-L514`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/agent/backends/session.py#L490-L514)。

### 4.3 远端 attempt 恢复

远端 driver 重启不是从 search checkpoint 恢复，而是 `observe(run_id, attempt_id)`：读取远端 `request.json`，用本机 launch ledger 校验 digest，重新 watch/collect/validate/store；如果 request 被编辑过（例如篡改 numerics role），直接拒绝。见 [`harness/runner.py#L248-L265`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/runner.py#L248-L265)。

### 4.4 训练生命周期 checkpoint 不是搜索 checkpoint

候选 promotion 的 `save`/`resume` 是被测训练生命周期：它检查“保存后能否从指定 update 继续，并保持 loss/eval/状态一致”；搜索 checkpoint 则是控制器恢复。两者不能共用一个抽象或一份 receipt。测试固定了一个具体值：toy workload 24 updates，默认 `save_at=12`，save run 用 `--steps 12`，resume 从 update 13 继续。见 [`test_checkpoint_save_at.py#L26-L35`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/tests/cpu/project/test_checkpoint_save_at.py#L26-L35)、[`test_checkpoint_save_at.py#L61-L75`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/tests/cpu/project/test_checkpoint_save_at.py#L61-L75)。

## 5. 与用户图片中的 TaskPack → AgentPack → Runtime / EngineTuner 区分

固定提交的真实开源对象是：`TaskSpec`/`infrarsi.yaml` 任务合同、`agent` 的独立 request/answer 协议、search strategy/controller、`ProjectRunner`/harness、runtime frozen zone + overlays、signed receipt、experience store，以及独立的 dispatch queue。`INTERFACES.md` 的 ownership 表明确把 contracts、runtime、harness、dispatch、agent 分开，见 [`INTERFACES.md#L5-L19`](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md#L5-L19)。

在该固定提交的源码、`INTERFACES.md` 和论文文本中，没有 `TaskPack`、`AgentPack`、`EngineTuner` 这三个同名接口，也没有“Block → 整层 → 负载特化”的已实现继承阶段。用户图片可以作为 FOW 的产品化叙事：

`TaskPack → 自进化优化器（选择、执行、验证、收集、优化、更新）→ AgentPack → Runtime`，以及 `EngineTuner` 的 Block/整层/负载特化分阶段；但它不能被写成“InfraRSI 现成实现”。InfraRSI 论文真正声称的“两级 RSI”是**单次 run 内在线修正先验**与**跨硬件 experience bank 蒸馏**，不是上述四个包或三阶段 tuner 继承；见论文摘要和 Figure 1 / §3.1（论文 §3，尤其 §3.1 的五阶段说明）。

## 6. FOW 可借鉴的最小接口与禁止混淆点

### 6.1 建议接口

FOW 可以把上述边界收敛成以下接口（名称只是建议）：

```text
TaskContract
  task_digest, workload, eval_window, tolerance, frozen_files, editable_files, budget

ProposalRequest
  request_id, role, prompt_digest, schema, context_snapshot, answer_path, max_attempts

DispatchRequest
  run_id, attempt_id, task_digest, candidate_config, overlay_digest,
  reference_receipt_id, data_manifest, purpose, lease_scope

EvaluationReceipt
  attempt_id, request_digest, code/config/overlay digests, signals_digest,
  per_step/window metrics, invariant checks, valid, invalid_reasons, cost, signature

SearchCheckpoint
  sequence, code_hash, flow_state, controller_state, rng_state, last_progress

PromotionDecision
  candidate_id, reference_attempt, candidate_attempt, resume/eval/test gates,
  noise_margin, tried_items, promoted

ApplyPlan
  run_id, base_snapshot, diff, manual_steps, conflicts, write_mode, target_branch
```

这些接口的关键不是字段数量，而是：`ProposalRequest` 不能直接变成 `EvaluationReceipt`；`EvaluationReceipt` 必须能追溯到 `DispatchRequest`；`PromotionDecision` 必须引用新鲜复测 receipt；`ApplyPlan` 默认只读，写入需要显式动作。

### 6.2 禁止混淆

- **Agent answer ≠ candidate result**：模型答案是建议，真实 step-time/loss/cost 只能来自执行与验证。
- **Agent session request ≠ dispatch queue item**：前者调度一次模型回答，后者调度 GPU/节点上的 handler。
- **receipt.valid ≠ promoted**：receipt 通过单次检查仍要经过 fresh pair、noise margin、resume/eval/tests 和 source-path 审计。
- **search screen ≠ promotion**：搜索候选只是观察；晋级会重新跑 reference/candidate。
- **promotion ≠ apply**：晋级只写入 `result.json`/报告和推荐；用户确认后才 `apply --write`。
- **search checkpoint ≠ training checkpoint**：前者恢复 controller，后者验证训练状态连续性。
- **experience write-back ≠ repository apply**：经验库在 run 结束阶段独立写回，不等用户把 patch 应用到工作树。
- **report ≠ new evaluation**：report 只渲染已有事实；中断也应报告已经完成的部分。
- **远端 receipt ≠ 本机可信事实**：必须经过 request ledger、signals 重算、reference/numerics 校验和签名验证。

对 FOW 的直接约束是：先把“请求、调度、评测、证据、晋级、写入”做成可追溯的不同状态，再决定是否采用图片中的 Pack/Tuner 叙事；不要把叙事层级当成 InfraRSI 的代码事实。
