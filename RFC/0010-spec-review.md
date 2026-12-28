# RFC-0010：InfraRSI 迁移规格审查

状态：Review / 不批准以“已正确迁移 InfraRSI”表述

## 结论

RFC-0000–0008 保留了 InfraRSI 的外层结构：固定合同、Doctor / baseline、候选试验、可验证 receipt、独立复测、成本记录和经验复用。这部分可以称为 **InfraRSI-inspired control plane**。

但它们还不是 InfraRSI 的正确算法迁移。核心搜索算法、噪声门槛、数值判定、经验适用条件和实验边界有几处实质偏差；`Approve`、Team Service、RepositoryBinding、disposable worker、fencing、Apply reconcile 则是 FOW 自己增加的产品与安全协议，不能写成 InfraRSI 原有能力。若不区分这两类内容，读者会把未验证的 Pallas/TPU 设计误读为论文和固定提交已经证明过的实现。

本审查只看规格与原始材料，没有复审 FOW 当前 Python 运行行为。

## 1. 材料范围：读到与没读到

### 已读

- 论文 [InfraRSI: Harnessing Recursive Self-Improvement for Training Infrastructure](https://arxiv.org/pdf/2611.11558)，包括 §1–§6、Table 1–Table 6、Appendix A / Table 8。本文引用的是论文 v1（论文标注 `arXiv:2611.11558v1`, 2026-11-08）。本机 PDF SHA-256：`D6F235002E94B2B84A0BCC45BB36538D08E4B3C029CF244BB665A039B08445C2`。
- [TokenRhythm/InfraRSI 固定提交 512f8ea784054f4ca3331d03cc6589267a4cbdf5](https://github.com/TokenRhythm/InfraRSI/tree/512f8ea784054f4ca3331d03cc6589267a4cbdf5)：`INTERFACES.md`、`agent_skill/.../references/contract.md`、`references/workflow.md`、`contracts`、`project/flow.py`、`project/doctor.py`、`project/apply.py`、`search/engine.py`、`search/bcomp.py`、`search/ledger.py`、`verify/verifier.py`、`experience/store.py`、`experience/runs.py`、`harness/signing.py`、`harness/leases.py`、`harness/ledger.py` 及相关测试。
- FOW 的 [RFC-0000](./0000-research.md)–[RFC-0008](./0008-execution-isolation-and-release-gate.md)。

### 没读到 / 原始材料没有提供

- `INTERFACES.md` 声称设计权威还包括 `reports/...`、`design/...`、`RUN_MATRIX.yaml`；这些路径不在该固定提交的仓库树中，因此本文没有把它们当作可核验来源。
- 论文 Table 4–Table 6 背后的完整 GPU 日志、逐 trial receipt 和原始统计数据没有随 PDF 或该提交一起提供。本文判断“论文报告了什么”以论文表格和章节为准，不把表格外推成 Pallas/TPU 结果。
- 固定提交没有 Pallas、JAX 或 TPU adapter；其公开接口和 adapter 以 Megatron-Core / 多 GPU 训练为中心。没有读到 Pallas v6e 的实现或硬件实测，所以 FOW 的 Pallas 迁移只能判定为待验证的产品移植。
- 没有复审 FOW 的 Python 运行路径，也没有审计 OpenHands、LangGraph、Optuna、Temporal；它们不是本次 InfraRSI 迁移判断的证据。

## 2. 逐 RFC 判断

| RFC | 判断 | 关键结论 |
|---|---|---|
| 0000 | 部分正确 | 五阶段骨架、合同、receipt、独立复测、经验库方向对；把 `Approve` 和 lease/fencing/reconcile 的团队语义写成 InfraRSI 原有能力，超出了来源。核心搜索算法没有进入迁移清单。 |
| 0001 | 产品边界成立，实验依据不足 | Pallas Kernel 是 FOW 的产品选择，不是论文已验证的目标；“TPU v6e 上稳定延迟降低 10%”必须标为 FOW policy / 示例目标。 |
| 0002 | 运行时骨架部分正确，阈值和状态语义不正确 | 固定 16 trial、10% 最小提升、2% noise margin、`rel_l2/top1` 不能作为 InfraRSI 默认规则；并行 trial 也没有对应的 InfraRSI 语义。 |
| 0003 | 适配器草案，不是算法迁移 | Receipt 文件名、compile/correctness/benchmark 只是 Pallas 适配形状；没有列出 InfraRSI 的 16 项验证和组合搜索机制。Experience key 缺少关键环境维度。 |
| 0004 | FOW 新增产品层 | Team、Projection、权限和 Agent Bridge 在 InfraRSI 原始论文/固定提交中没有对应的 Team Service authority。Experience 页面也没有表达完整的兼容性筛选。 |
| 0005 | FOW 迁移工程设计 | 备份、journal、ID mapping、rollback 是合理的 FOW 要求，但不是 InfraRSI 证据。不要把它们作为“已从 InfraRSI 迁移”的结论。 |
| 0006 | 验收框架不完整 | happy-path demo 覆盖了外层生命周期，没有验收搜索模型、噪声校准、经验负迁移和论文中的 tolerance/noise ablation。 |
| 0007 | 当前最接近可执行协议 | canonical candidate、trusted/untrusted receipt、确定性评价和 review ref 方向好；仍需补全 Pallas 等价的 16 项 verifier，以及把 server authority 标为 FOW extension。 |
| 0008 | 安全/release 扩展 | 固定提交确实有签名、launch ledger、lease/occupancy；没有读到 FOW 所写的 team authority、fence token、worker quarantine、Apply unknown reconcile 全套语义。 |

## 3. 必须修订的发现

### F1 / P0：迁移了生命周期名词，没有迁移 InfraRSI 的搜索算法

**读到的来源。** 论文 §4.1–§4.3（印刷页 7–10）把 `run` 定义为有状态的组合搜索，而不是“Search Controller 生成多个 Candidate”。它包含：

1. 前三个完整 trial 固定为 experience-seeded、与第一个大旋钮不同的 prior-best、合法随机配置；
2. 跨所有 trial 更新 Cholesky Bayesian time surrogate；
3. 用 right-censored Tobit memory ledger 处理 exact peak、OOM lower bound 和 thrash interval；
4. 用实测结果校准 LLM prior，并安排被 prior 否决但不确定性高的 contrarian probe；
5. 把 OOM 归因成 memory shortfall，把 crash/hang 归因成最小冲突 tuple；
6. 用 bundle completion 把高收益 OOM 配置和 memory saver 组合；
7. 在 plateau 时只在 `Kbig` 上做 trust-region escape、tabu 去重和 warm restart；
8. 后期把 verified code patches stacking，并压缩旧轨迹。

固定提交对此有直接实现证据：[bcomp.py:L14-L37](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L14-L37)、[bcomp.py:L39-L74](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L39-L74)、[ledger.py:L1-L33](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/ledger.py#L1-L33)、[engine.py:L325-L340](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/engine.py#L325-L340)。

FOW 只有泛化描述：[RFC-0002:L60-L62](./0002-work-contract-and-runtime.md#L60-L62) 说“更新候选优先级”，[RFC-0003:L32-L40](./0003-pallas-kernel-vertical-slice.md#L32-L40) 只列 `config_candidate / patch_candidate / experience_candidate`。这三类对象不等于上述搜索策略；`max_trials: 16` 也不等于组合搜索。

**具体修订。** RFC-0002/0003 增加 `SearchPolicy`，至少冻结以下字段：`start_order`、`noise_policy`、`time_model`、`memory_model`（Pallas 没有显式 memory cliff 时应写 `not_applicable`，不能静默省略）、`failure_attribution`、`bundle_completion`、`escape_policy`、`patch_stacking`、`visited_signature`、`decision_log`。若 v1 只做三类候选而不移植这些机制，应把产品定位改成“受 InfraRSI 合同/验证启发的 Pallas search”，不要称为 InfraRSI 算法迁移。

**反例。** 只有“从历史经验拿一个配置 + Agent 生成 patch + 并行跑几次”，遇到一个 tile 配置编译失败或 VMEM OOM 时，无法判断是候选本身失败、组合冲突，还是需要一个 memory-saving partner；它会重复同一失败，正好落入论文 §2.2 的 single-incumbent / memory-cliff failure mode。

### F2 / P0：固定 10% 提升和固定 2% 噪声门槛违背论文的关键实验结论

**读到的来源。** [RFC-0002:L28-L39](./0002-work-contract-and-runtime.md#L28-L39) 把 `min_improvement: 0.10` 和 `noise_margin: 0.02` 写进 Contract。RFC-0003 只说“性能提升超过噪声”：[L59-L69](./0003-pallas-kernel-vertical-slice.md#L59-L69)。

论文 §2.2、§4.1、Table 6 说明 paired step-time noise 从 dedicated H100/H200 的 `0.04%–0.10%` 到 shared host 的 `6%+`；固定 2% 会在安静节点丢掉 `0.5%–1.5%` 的通信 overlap / incremental patch，也可能在 noisy host 接受 jitter。论文默认 promotion gate 是 `exp(2σ_pair)-1`；Table 6 的 fixed 2% 只是 Qwen3.5-9B / 8×H100 上的 ablation，不是通用默认。

源码对应：[engine.py:L325-L340](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/engine.py#L325-L340) 按 measured/fixed noise 计算 `sigma_pair`；[flow.py:L334-L340](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L334-L340) 在 promotion 时用 `expm1(2 * sigma_pair)`；[verifier.py:L484-L507](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/verify/verifier.py#L484-L507) 只接受 fresh re-run 超过该 margin。

`10%` 可以是用户的优化目标或停止条件，不能是 validity gate。否则 FOW 会拒绝论文明确认为应当可组合的微小改进，也无法比较不同硬件/共享程度上的结果。

**具体修订。** 把 `noise_margin` 改成 `noise_policy`：声明采样来源（paired reference、split-half、robust median）、统计量、最小 floor、搜索 gate 和 promotion gate。默认写成 `search: max(2σ_pair, declared_floor)`、`promotion: exp(2σ_pair)-1`，并把 `target_improvement` 与 `acceptance_predicate` 分开。验收同时要求一组 quiet-host、shared-host、固定 2% ablation，报告“因噪声被拒绝的候选数”和“最终 fresh re-run margin”。

### F3 / P0：把 lifecycle forward tolerance 错当成 InfraRSI 的主数值合同

**读到的来源。** [RFC-0002:L22-L27](./0002-work-contract-and-runtime.md#L22-L27) 把 `rel_l2: 0.05`、`top1_agreement: 0.90` 放在主 `numerical_tolerance` 下；RFC-0003 又只要求一个“数值正确性命令”。

固定提交的 `INTERFACES.md` 明确把这两个数放在 lifecycle 的 `forward_tolerance`，用于 save/resume/export/forward compare：[INTERFACES.md:L109-L113](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md#L109-L113)。它们不是训练候选的完整主验收规则。

论文 §3.3–§3.4、Appendix A / Table 8 的主数值规则是预声明的 loss window tolerance，结合 `same_data` 时的 per-update bound、first-update gradient norm、允许的 precision menu；默认相对 tolerance 是 3%，还会依据 reference repeat 的噪声调整。源码的映射在 [verifier.py:L122-L149](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/verify/verifier.py#L122-L149)、[verifier.py:L253-L299](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/verify/verifier.py#L253-L299)、[verifier.py:L354-L419](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/verify/verifier.py#L354-L419)。

**具体修订。** 把 Pallas correctness 写成 adapter-specific predicate：明确比较对象是输出 tensor、LSE、梯度、随机数路径还是 end-to-end reference；明确 exact / per-element / relative L2 / top-k 等模式；明确 shape、dtype、输入顺序、seed 和 mask 的边界。`0.05/0.90` 只有在 Pallas 实验单独测出并写入 profile 后才能使用。RFC-0007 的 `invariant_set` 必须列出逐项规则，不要用一个 `correctness_passed` 遮住未检查项。

**反例。** 一个候选只改变了 benchmark 输入的 shape 或随机顺序，L2 仍然小于 0.05，top-1 仍然高于 0.90，但它没有按原 workload 执行；论文的 `same_workload / same_data` 会拒绝，当前 RFC 的主合同没有明确拒绝它。

### F4 / P0：Experience 检索键没有表达 InfraRSI 的适用条件，无法防住 sign flip

**读到的来源。** [RFC-0003:L73-L77](./0003-pallas-kernel-vertical-slice.md#L73-L77) 只列 `hardware、framework_version、kernel_family、input_signature、dtype、memory_budget、previous_failures`；[RFC-0004:L21-L23](./0004-team-console-and-collaboration.md#L21-L23) 仍然只按 kernel/hardware/framework/result 展示。

论文 §5.1–§5.3 要求 Environment 至少包含 GPU SKU、node count、per-node GPU count、interconnect fabric、software versions、model dimensions、parallel layout；匹配还区分 framework、model family、sequence-length bucket，以及 topology-sensitive balance 的 GPU/node/interconnect/parameter-scale/layout。经验先做 covered/partial/null/unobserved 筛选和 environmental distance 排序，实际 target observations 再更新 posterior。论文 Table 3 已给出反例：同一个 `tp=2` 在 H20 为 `+24%`，在 H100 为 `-4%`；`te_fp8_attn` 在 H200 变成 `-8%`。

源码中的条件不是展示字段，而是硬筛选：[store.py:L351-L367](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L351-L367) 检查 framework、model family、sequence length，以及 balance 类的 GPU/node/interconnect/parameter bucket/layout；[store.py:L379-L417](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L379-L417) 再按 readability、tier 和 distance 排序。

**具体修订。** 把 Experience schema 拆成 `Environment / Observation / Effect` 或等价的三个明确层次，增加 `gpu_class`、`nodes`、`devices_per_node`、`interconnect`、`software_versions`、`model_family`、`parameter_bucket`、`sequence_bucket`、`parallel_layout`、`reference_state`、`evidence_tier`、`noise_pct`。规定：

- 检索先做 compatibility scope，返回 `covered / partial / null / unobserved`；
- partial 只能初始化 prior，不能直接晋级候选；
- 实测 target observations 覆盖历史 prior；
- transfer ablation 排除 same-task + same-SKU，另测 cold-start / all-pack / cross-SKU；
- 负向经验必须绑定可复现的条件，不能用 `previous_failures` 字符串替代。

### F5 / P1：Pallas/TPU 是产品移植，论文和固定提交没有给出这条数据边界

**读到的实验边界。** 论文 §6.1 / Table 4 只测四个训练任务：Qwen3.5-9B on 8×H100、Gemma-4-26B-A4B MoE on 8×H200、Qwen3.8-27B on 8×H200、Qwen3.5-35B-A3B MoE on 16×H100；§6.2 只在 Qwen3.5-9B / 8×H100 做 transfer；§6.3 只在同一 H100 workload 做 tolerance/noise ablation。论文没有 Pallas、JAX、TPU v6e 结果。

固定提交的接口也以 Megatron-Core 为训练 adapter：[INTERFACES.md:L11-L18](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md#L11-L18)；该提交没有 Pallas/JAX/TPU adapter。因而 [RFC-0001:L16-L24](./0001-product-reset.md#L16-L24) 和 [RFC-0003:L5-L30](./0003-pallas-kernel-vertical-slice.md#L5-L30) 是 FOW 自己选择的新垂直链路，不是已由 InfraRSI 验证的迁移结果。

**具体修订。** 把文案改为“InfraRSI 的合同/验证/经验模式在 Pallas 上的适配”，并新增 Pallas pilot 的数据边界：至少一个固定 kernel family、多个 shape/dtype、compile cache cold/warm、correctness seed、TPU allocation 变化、shared/noisy timing、OOM/VMEM/compile failure 分类，以及同一套 noise/tolerance/experience ablation。完成前不要把 RFC-0001 的 TPU 示例写成系统能力证明。

### F6 / P1：Receipt 文件布局和评价谓词过于抽象，掩盖了 16 项 verifier

**读到的来源。** RFC-0003 规定每个 Trial 产生 `compile.json / benchmark.json / correctness.json / profile.json`：[L42-L57](./0003-pallas-kernel-vertical-slice.md#L42-L57)；RFC-0007 把评价压缩成 `compile_passed AND correctness_passed AND invariants_passed AND metric_predicate_passed AND budget_not_exceeded`：[L126-L138](./0007-pallas-domain-protocol.md#L126-L138)。

InfraRSI 的 receipt 是一个由 harness 重新推导、签名并验证的事实集合：[INTERFACES.md:L31-L56](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/INTERFACES.md#L31-L56)。论文 Appendix A / Table 8 的 16 项检查覆盖五层：

- L1：完成、无错误、memory cap；
- L2：same workload、same data、same model、frozen files；
- L3：optimizer steps；
- L4：loss tolerance、gradient norm、precision、以及配置的 eval/resume/user tests；
- L5：harness clock 与脚本时间一致、fresh back-to-back speed reproduction。

FOW 目前没有把这些检查映射成 Pallas 等价项，也没有说明 required evidence 缺失时是 reject、`UntrustedEvidence` 还是仅 warning。

**具体修订。** RFC-0007 增加一张 Pallas verifier matrix，逐项写出 source、predicate、required/optional、failure class、receipt signer 和 re-derivation method。至少覆盖：compile exit / runtime error / memory cap、输入 shape/dtype/seed/数据 digest、输出和 LSE correctness、迭代/更新次数、冻结文件、benchmark clock consistency、fresh baseline/candidate pair。把文件名从“组成 verifier”改成“artifact storage”；真正的晋级条件必须落在 typed predicate 上。

### F7 / P1：并行 Trial 与 InfraRSI 的顺序反馈不兼容，预算定义也不清楚

**读到的来源。** [RFC-0002:L28-L32](./0002-work-contract-and-runtime.md#L28-L32) 允许 `max_parallel_trials: 4`；[RFC-0003:L79-L81](./0003-pallas-kernel-vertical-slice.md#L79-L81) 和 [RFC-0006:L17-L28](./0006-acceptance-and-delivery.md#L17-L28) 把并行 Trial / Agent A-B-C 并行执行列为完成标准。

论文 §4 的模型在每个 observation 后更新，再决定下一步；固定提交的 [flow.py:L701-L721](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L701-L721) 建立一个有状态 search context，`Engine` 逐次读写候选、噪声和模型。源码没有“多个候选同时运行、以部分结果更新同一 search generation”的语义。InfraRSI 还把 reference、search、promotion、profile 和 LLM 成本分开记账：[flow.py:L822-L830](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L822-L830)；README 说明默认 16 个 full search runs，但 reference/promotion 不占 search budget。

**具体修订。** Pallas v1 默认 `max_parallel_trials: 1`。若必须并行，定义 `SearchGeneration`：在 generation 开始时冻结 model/prior/noise snapshot，先原子预留 trial/GPU/API 预算，generation 内禁止使用尚未完成的结果选新候选，结束后统一更新模型并记录 `SearchDecision`。把 `search screens`、doctor/reference、profile、promotion、retest、LLM tokens/API cost 分开计数。

**反例。** Candidate A 的 compile 失败释放了一个资源，Candidate B 的半程 benchmark 先返回，控制器立刻据此改变 memory prior 并发出 Candidate C；A/B 的结果来自不同 generation，最终 receipt 却只带一个 `contract_digest`，无法重放当时的决策，也无法解释 budget 是否超支。

### F8 / P1：Approve、Team Service、fencing 和 Apply reconcile 是 FOW 新协议，不是 InfraRSI 原有语义

**读到的来源。** RFC-0000 把骨架扩成 `Contract → Doctor → Search → Measure → Verify → Approve → Apply → Experience`：[L62-L70](./0000-research.md#L62-L70)；RFC-0002 要求 Approval 才能 Apply：[L68-L74](./0002-work-contract-and-runtime.md#L68-L74)；RFC-0007 要求 Approval 绑定 ApplyOperation：[L140-L156](./0007-pallas-domain-protocol.md#L140-L156)；RFC-0008 再定义 Team Service authority 和 `pending → applying → ... → unknown`：[L37-L66](./0008-execution-isolation-and-release-gate.md#L37-L66)、[L122-L128](./0008-execution-isolation-and-release-gate.md#L122-L128)。

论文的五阶段是 `init → doctor → run → report → apply`（§3.1，印刷页 5–6），没有 Approval stage。固定提交的 apply 是读取 `result.json` 后生成 plan，检查工作树冲突，可选新 branch 并写文件：[apply.py:L22-L71](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/apply.py#L22-L71)、[apply.py:L93-L108](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/apply.py#L93-L108)。没有 `Approval` 对象、`approval_id`、operation generation 或 Apply unknown journal。

这是可以保留的 FOW 产品/治理扩展，但要标注为“new FOW protocol”。不要在 RFC-0000 的“源码接口展示”段落中把它与 InfraRSI 原生能力并列。若要保留 `APPLY_UNKNOWN`，必须补出 apply journal、目标 snapshot、crash-before/after 语义和 reconcile 状态机的独立设计与测试。

固定提交确实支持三类较窄的信任原语：HMAC receipt：[signing.py:L112-L154](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/signing.py#L112-L154)；driver 侧 launch ledger：[ledger.py:L64-L109](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/ledger.py#L64-L109)；node occupancy / lease acquire-release：[leases.py:L47-L85](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/leases.py#L47-L85)。这些原语不能推出 Team Service authority、cross-team permission、fence token 或旧 worker quarantine。

### F9 / P1：RFC 内部把 ContractDraft、ContractSpec、用户路径和管理员绑定混在一起

**矛盾位置。** RFC-0002 的 Contract 示例允许直接传 `repository`、`repository_revision`、`target_paths`、`hardware`：[L16-L21](./0002-work-contract-and-runtime.md#L16-L21)；RFC-0003 要求用户提供“仓库路径或组织仓库引用”：[L17-L17](./0003-pallas-kernel-vertical-slice.md#L17-L17)。但 RFC-0007 又规定服务器签发的 ContractSpec 只能引用 `repository_binding_id`、`base_revision`、`pallas_execution_profile_id`，且客户端不能传任意路径、主机或 shell：[L29-L49](./0007-pallas-domain-protocol.md#L29-L49)；RFC-0008 同样要求 Contract 只能引用管理员登记的 RepositoryBinding：[L22-L35](./0008-execution-isolation-and-release-gate.md#L22-L35)。

**具体修订。** 明确两层：

- `ContractDraft` 可以接受用户的 repo/ref/kernel hint；服务端把 hint 解析成已登记的 `RepositoryBinding` 和 `PallasExecutionProfile`；
- `ContractSpec` 只保存 binding/profile ID、resolved base revision、workload manifest digest、invariant set、metric predicate、budget reservation 和 allowed mutations；不保存可直接执行的 arbitrary host/path/shell。

RFC-0002 的 YAML 示例应改成 ContractDraft 或 ContractSpec 二选一，不能同时使用两套字段。否则实现者会照示例绕过 RFC-0007/0008 的安全边界。

### F10 / P1：所有失败都写入 negative Experience 会制造错误经验

**读到的来源。** RFC-0002 写成“所有失败都进入 Experience Library 的 negative evidence”：[L110-L117](./0002-work-contract-and-runtime.md#L110-L117)。

论文 §5.3 的 write-back 条件是：通过 verification invariants、numerical tolerance 和 paired noise gates 的 observations 才打包写回；不是把每一个 crash、host retry 或 audit-excluded trial 当成通用经验。源码还区分了 valid full-fidelity observation、OOM probe lower bound，以及 promotion turned down 的 candidate（后者排除）：[runs.py:L163-L171](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/runs.py#L163-L171)、[runs.py:L214-L260](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/runs.py#L214-L260)。

**具体修订。** 把 negative Experience 分成：

- `campaign_failure`：只留在当前 Work 的 audit ledger，包含完整成本；
- `attributed_constraint`：只有能归因到复现条件的 OOM lower bound、thrash interval、最小 crash/hang conflict tuple 才能跨 Work 复用；
- `unresolved_failure`：禁止影响后续 prior，只能提示人工复核。

经验晋级必须绑定 failure class、reproduction count、environment scope、receipt/artifact digest 和 noise/host status。短暂的 TPU allocation 失败、网络断开或未签名外部 evidence 不能成为“这个 knob 不可用”的经验。

## 4. 论文消融与验收缺口

RFC-0006 目前主要验收流程能否跑通，没有复现论文用来证明方法成立的消融边界。至少补下面的矩阵：

| 维度 | InfraRSI 原始实验 | FOW/Pallas 必须补的等价实验 |
|---|---|---|
| 端到端数据 | 4 个 dense/MoE 训练任务，H100/H200，单节点和双节点，Table 4 | 至少声明 Pallas kernel family、TPU SKU、shape/dtype 数量和是否跨 host；不能用一个 FlashAttention shape 代表通用 Pallas |
| Experience transfer | cold start、all eligible packs、cross-SKU；Qwen3.5-9B / 8×H100，Table 5 | cold / all / cross-hardware 或 cross-shape；排除 same-task + same-SKU replay，报告 final gain 和达到 90% peak 的 trial/cost |
| 数值 tolerance | 0.10%、3.00% default、50.00%；Table 6 Part B | Pallas correctness 规则至少跑 strict/default/relaxed，说明是否比较 per-element、LSE、梯度或 end-to-end output |
| 噪声 | calibrated noise 与固定 2% floor 对照；Table 6 Part B | quiet/shared 或不同 TPU allocation 的 paired noise；固定 2% 只能作为 ablation，不能作为默认 |
| 搜索组件 | multi-start、global time/memory model、prior revision、bundle completion、big-knob escape、patch stacking | 每个组件至少一个 `off` arm；报告候选数、失败数、GPU/TPU 时间、LLM tokens、最终 speedup 和 no-winner 率 |
| 失败边界 | reward hacking、OOM/compile cliff、timer skew、数值 drift、负迁移 | 用 Pallas 对应的 shape/dtype/compile cache/VMEM/collective/clock 反例；失败必须保留成本，不得只报告成功候选 |

没有这组 ablation 时，RFC-0006 的“最终 Demo”只能证明工作流连通，不能证明 InfraRSI 方法已迁移。

## 5. 建议的最小修订顺序

1. **先改叙事。** 将 RFC-0000 的“直接吸收”改为“保留 InfraRSI 的合同/验证/经验原则；搜索算法与 Team/Apply 协议分别标注为移植或 FOW 新增”。
2. **再冻结 ContractSpec。** 解决 RFC-0002 / 0003 与 RFC-0007 / 0008 的路径、host、profile 字段冲突。
3. **补 `SearchPolicy` 和 verifier matrix。** 在实现前写清 noise policy、16 项 Pallas predicate、candidate signature、failure attribution 和 search generation 语义。
4. **把 Experience schema 做成条件筛选。** 先过滤兼容性，再检索；区分 prior、measurement、verified write-back 和 negative constraint。
5. **默认串行搜索。** 只有定义 generation snapshot 和原子 budget reservation 后才允许 parallel Trial。
6. **补 Pallas-specific experiment plan。** 在论文没有覆盖的 TPU/Pallas 边界上建立自己的 baseline、ablation 和 failure corpus。

在完成上述修订前，最准确的总称是：

> FOW v2 是一个以 InfraRSI 的 contract / receipt / independent verification / experience 观念为输入、面向 Pallas/TPU 和团队协作的重新设计；它还不是对 InfraRSI 算法和实验结论的等价迁移。
