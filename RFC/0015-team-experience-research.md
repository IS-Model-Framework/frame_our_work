# RFC-0015：团队怎样复用一次优化的经验

2026-12-27 · 独立调研与设计建议 · 接续 [0009 论文对读](0009-infrarsi-deep-dive.md) 和 [0012 执行架构](0012-infrarsi-architecture.md)

**下一位同事要知道的是：在我的负载上，值得先试什么，哪些组合曾经失败，证据在哪里？** 例如，InfraRSI 的公开数据支持打开交叉熵融合，但同一个包也警告：在指定版本上搭配 `te` 实现会造成数值偏差。只检索“最佳配置”会漏掉后半句。[原始记录][seed]

建议 FOW 先交付一条可复查的路径：甲提交一次试验，乙在另一个 Work 看到适用条件、收益和反例，选择一个起点，重新测量。**经验给出依据，技能解释如何判断，节点执行登记过的操作。** 三者可以分别升级或撤回。下文第 1–3 节是上游资料与本次复算，第 4–6 节是 FOW 建议。

## 1. 论文证明了什么

[论文 v1 §5.1–5.3，表 3](https://arxiv.org/pdf/2611.11558v1#page=10) 给出一个迁移风险：Qwen3-8B 的 `tp=2` 在 H20 上为 1.24×，在 H100 上为 0.96×。作者将反转归因于 AllReduce 开销超过矩阵乘收益。仅凭“同模型、同参数”复用一个方向就可能选错。论文因此分别记录环境、完整配置的观测，以及特定基准状态下改变某个机制产生的效果。

[§6.2、表 5 与图 4](https://arxiv.org/pdf/2611.11558v1#page=14) 和[作者博客的同一张表][blog]在 Qwen3.5-9B、8×H100 上给出以下结果。跨型号组同时过滤结构化经验包和提供给模型的迁移摘要，避免同任务、同型号历史从另一条入口漏入。

| 搜索可见的历史 | 最终加速 | 首次达到共同门槛 | 到达时 GPU·h |
|---|---:|---:|---:|
| 冷启动，无历史包 | 1.70× | 15 次内未达 | 未达 |
| 所有符合条件的包 | 1.70× | 17 次内未达 | 未达 |
| 仅其他 GPU 型号 | 1.82× | 第 9 次 | 2.97 |

门槛为 `ln(S) ≥ 0.9 × ln(S★)`，按 `S★=1.82` 约为 `1.714×`（图中标作 `1.72×`），不能拿 `0.9 × 1.82` 比。前两组到预算结束仍未达标，不能把 15 和 17 当作达标次数。**这组实验支持评估检索的选择性**：全量组终值与冷启动相同。它没有单独测出“多一条经验”的边际收益，也没有给出 TPU 上的收益。

[§6.3、表 6](https://arxiv.org/pdf/2611.11558v1#page=15) 另做了两种审计。构造的 40 个用例中，28 个单项扰动被拒，12 个正常变体通过。重新判定 1,212 次历史执行时拒绝 400 次，其中 39 次只有数值层抓到。前者测验证器能否识别指定错误，后者说明即使计时和负载等检查都通过，仍需独立核对数值。

## 2. 固定源码：从一次运行到下一次选择

### 2.1 写回的单位是包，判断可信度的单位是观测和对照

[主流程][flow-write]先执行晋级检查；存在经验计划时，调用 `runs.write_back()`。这发生在 `run` 内，不等待用户执行 `apply`。论文 §5.3 概括了通过验证的正向经验，实际 [写包逻辑][write] 还保留了失败信息：

- 缺模型规模或序列长度时跳过写包。从候选父链还原完整配置，加入参考 `c0`，汇集未中止的 `full/rescore`；有效耗时取几何均值，保留样本数。晋级检查有失败项的候选不能以 `ok` 写回。没有参加晋级的有效初筛也可能写入。
- 没有完整记录时，明确的探测 OOM 可以留下内存证据。普通探测崩溃不作 OOM。另有[启动失败约束][learned]，区分一起失败的集合、重复出现的参数对和单独失败的值，按框架、已知软件版本和可映射状态限定范围。
- 包头可标 `tier=verified`，包内仍有不同 `status`。校验通过后先写 `.part` 再替换 `INFRARSI_HOME/experience/runs/<run_id>.jsonl`。[加载器][load]读取随附种子、本地目录及额外文件，跳过无效或重复 ID 的包。原子替换解决读到半个文件的问题，不负责团队权限或并发审批。

**导入含义：** 不能把包头的 `verified` 翻译成“包里每个候选都独立复测通过”。连记录的证据粒度也不同：[种子中 `add-fused_cross_entropy`][seed] 的 `evidence` 只列了 `ref`，仅凭这一行无法重建完整对照。

### 2.2 本次复算：为什么论文写 543，代码能读出 545

对[固定提交的种子目录][seeds]逐行计数：11 个 pack、191 个 env、698 个 observation、543 个显式 effect、237 个 rule、39 个 constraint。观测中 `ok=646, oom=33, crash=18, invalid=1`。调用 [`seed_store()`][seed-loader] 后得到 **545** 个 effect。[装载过程][load]保留显式效果，再补入尚未由同一对证据表示的推导效果；[配对函数][derive]只比较同环境的两条 `ok`，允许一个机制连同其必要依赖一起变更。

新增两条恰好是 [H20 的 M44 → M61][h20] 和 [H200 的 HM61 → HM44][h200]。两条都把 `tp_comm_overlap` 作为主变化，`sequence_parallel` 记在 `with`，方法为 `independent_runs`。它们的开关方向相反，不能把原始加速比直接并排解释为硬件差异。**多两条推导，不是多跑两次，更不是多两次独立复测。**

### 2.3 实例：开关有收益，特定组合仍不合格

本次从 [H200 的 Megatron 0.13.0 种子][seed] 取 `h200-8b` 作为查询环境（8 卡、dense、序列 4096、mock 数据）。[机制表][mech]把 `--cross-entropy-loss-fusion` 映射为 `fused_cross_entropy`。针对 `off → on` 查询，两个来源状态的测量分别为 `1.00715×` 和 `1.00753×`。第一条 `ln(1.00715) ≈ 0.007125`，超过该条可读门槛 `2 × 0.14 / 100 = 0.0028`。[筛选与排序][rank]和[合并规则][level]给出：

| 改变查询条件，其他条件保留 | 本次运行结果 | 应如何理解 |
|---|---|---|
| 原环境 | `covered, n=2, gain≈0.007125` | 取排序靠前的值，非两条均值；`n` 是可读证据数 |
| 只把模型族改成 `moe` | `partial, n=2` | 仍能看到方向，适用范围变了 |
| 只把框架改成 `other` | 0 条 | 框架不匹配，不能靠关键词补回 |
| 打开融合，分别指定 `te` 和 `native` | 只有 `te` 命中 `ce-te-invalid` | 该约束限定 Megatron `>=0.13,<0.14`；解除这一条不代表其他约束也消失 |

复现方法：在[固定提交][repo]根目录用项目 Python 环境执行下列代码。`seed_store()` 不读取个人历史，`_level` 是该版本的内部函数。最后一行只检查目标约束，避免把其他默认参数的告警算到此次改动上。

```python
from collections import Counter
from infrarsi.experience.store import SEED, seed_store, _level
from infrarsi.experience.pack import read_lines

rows = [r for p in SEED.glob('*.jsonl') for r in read_lines(p)]
print(Counter(r['kind'] for r in rows))
print(Counter(r['status'] for r in rows if r['kind'] == 'observation'))
s = seed_store()
print(len(s.effects), [e['id'] for e in s.effects if e.get('derived')])
f = s.envs['infrarsi-h200-megatron-2026-10/h200-8b']
m = 'fused_cross_entropy'
for q in (f, dict(f, model={**f['model'], 'family': 'moe'}), dict(f, framework='other')):
    ev = s.evidence(q, m, 'kernel', 'off', 'on')
    print(len(ev), _level(ev))
for impl in ('te', 'native'):
    cs = s.matching_constraints(f, {m: 'on', 'cross_entropy_fusion_impl': impl})
    print(impl, any(c['id'] == 'ce-te-invalid' for c in cs))
```

还有两个影响实现的细节：

1. [兼容性和可读性][rank]分开算。框架必须相同；模型族和序列长度参与覆盖判断。非 kernel 类还比较卡型、节点和每节点卡数、多节点互联、参数规模、并行布局等。证据按覆盖、可读性、等级、距离排序。反向查询翻转对数收益的符号，相关依赖不同会降级。`estimate/reported` 不算可读；无噪声时按方法取默认门槛。
2. [合并时][level]，同范围最高可信层中可读结果正负冲突，返回 `partial, conflict=True, gain=0`；范围覆盖却没有可读单项效果，返回 `null`。只测了联合变化时不能拆出单项收益。[参数覆盖函数][coverage]用 `none` 表示没有可用项，未注册 `x-` 机制最多给零增益提示。`null` 和“没测过”会引出不同的下一步。

### 2.4 命中不等于用过：两个不同的消费者

[主流程][flow-read]从参考收据生成指纹，[`plan_for()`][plan]解析关闭、自动或指定包范围；[通用计划][seeding]产出按机制的 `seeds`、适用基准、警告、组合和约束。然后要看具体策略消费了什么：

- **B-Comp 选整组起点。** [起点代码][bcomp]优先使用显式传入的包，否则按计划从[本地经验目录][home-packs]读包。[来源筛选][xfer]按数值环境分组，排除与目标数字相同的环境，要求有效 `c0` 和比它快的纯参数观测，排除 `x-patch`。按相似权重和收益排序，再[映射到目标合法值][map]、去重；没有可用来源时可回退到 guide。上例包里的参考叫 `ref`，不是 `c0`：它可供单项检索，却不能凭这条参考成为这里的整组赢家。数值环境比较也不等同于论文实验明确排除某 SKU 的数据切分。
- **WCS 改单项先验。** [调用点][absorb-call]把计划中的 `seeds` 交给 [`absorb()`][absorb]，只接受 `covered`、单参数、目标表中存在且不同于参考的值。用测得的对数收益替代原估计，标准差取下限和半个绝对收益中的较大值。看到 `partial` 仍带数值，不能据此推断 WCS 已采用它。

这两条是分策略的代码证据，并非同一轮必经的两个步骤。FOW 应分别记录“检索到、展示给人或模型、被策略采用、实际执行、复测通过”。

## 3. 技能、记忆与可复用节点的证据

| 一手来源 | 实际操作 | 对 FOW 的启发 |
|---|---|---|
| InfraRSI [MemoryDB][memory]、[章节检索][context] | SQLite 经验条目按标签集合交并比排序，同分优先新条目；技能章节按词项、标题权重和标签打分，默认最多 2 节、预算 4,000 tokens | 故障叙述和操作指引可以用文本检索；它们不能替代效果的环境检查 |
| [技能编写规则][skill]、[自检][check]、[反思写包][reflect] | 保存触发条件、反例和使用证据；检查提示词占位符、工具在收据视图上的表现、记忆结构和答案隔离。出错保留父包并记 `invalid_fallback` | 新版本先离线评测；区分“内容变了”和“下个任务真的用过”。这是 `rsi` 包路径，不能据此声称每次 `optimize` 都自动改技能 |
| [Agent Skills 格式][format]与[分步加载][disclosure] | 用 `name/description` 发现技能，激活后读取正文，需要时再取引用材料 | 目录可兼容 `SKILL.md`；团队额外登记版本、适用范围、证据和发布人 |
| MLflow [运行查询][mlrun]与[制品记录][mlartifact] | 按实验集合、过滤条件、排序和页游标查运行，另按 run ID 记录文件 | 常用指标建索引，原始 XPlane 等按摘要引用，查看证据时再取原件 |
| Optuna [`enqueue_trial`][optuna] | 固定参数以 `WAITING` 入队；源码说明并发调用仍可能重复 | “采用建议”只新增待测候选；团队服务事务内去重并预留预算 |
| Argo [模板引用][argo] | 步骤用 `templateRef` 指定模板资源、内部模板名，并传参数 | 复用定义，每次有独立调用；FOW 另钉住版本、权限、输入和输出收据 |

尤其注意 `node` 的含义。InfraRSI 的 [`node_wrapper.py`][wrapper] 启动一台计算节点上的 `torchrun`，记录进程退出和时钟；[`node_ext.py`][ext] 提供节点侧运行辅助。它们不能用来证明作者做了可拖拽、可发布的工作流节点。FOW 的节点定义在下一节，仍受 [0007 领域边界](0007-pallas-domain-protocol.md) 约束。

## 4. FOW 设计：团队保存什么，谁能改变结论

沿用 [0004 团队权限](0004-team-console-and-collaboration.md) 和 [0002 跨 Work 学习](0002-work-contract-and-runtime.md)。Team Service 持有团队事实，桌面端订阅投影。建议把一次观测、一条推论和一次采用分开存。这样修正归因时不用修改测量原件，同一条经验也可以在两个新 Work 得到不同结论。

| 记录 | 保存和关联方式 | 谁写，何时改变 |
|---|---|---|
| `Observation` | `team → work → candidate → trial → attempt`，绑定合同、代码树、profile、环境、输入清单、配置和 receipt 摘要。按测量范围保存原始值、单位、窗口、噪声、成本和失败分类。原件按团队和内容摘要取回 | 登记执行器交证据，服务核验后追加。成员上传件先归 `UntrustedEvidence`。重试产生新 attempt，不覆盖旧结果 |
| `Effect` / `Constraint` | 前者引用基线与候选，保存作用机制、变化方向、依赖、归因方法、增益及其噪声；后者引用复现记录、触发组合、适用版本与反例 | 服务按版本化规则推导。编译失败、数值错误、资源下界各自归因；失联只记运行故障。修正产生新版本，保留旧引用 |
| `RetrievalDecision` | 绑定目标 Work、冻结后的合同、Doctor 实况、基线、搜索代、索引快照及策略版本。逐条保存范围差异、证据来源、排序依据和采用理由；后续用候选和 attempt 引用它 | 每次决策追加。`covered` 属于本次查询，不能永久写成源效果的属性 |
| `AppliedExperience` | 引用晋级复测、审批、实际写入的 review ref、前后 revision 和回检 receipt | 服务确认写入且回检通过才生成。撤销追加事件，取消后续推荐资格，不抹去历史测量 |

`viewer` 查授权范围内的证据；`contributor` 提案、提交经验解释或技能草稿；`operator` 申请运行并占用资源；`approver` 批准具体写入；`admin` 管理登记的执行能力。建议经验包只作为交换快照，清单列明来源、版本、摘要和依赖。相同来源和摘要重导幂等，同 ID 异内容待核对。原件、索引、摘要缓存和模型上下文使用同一权限范围；个人模型凭据不随包同步。

### 检索时先限定可见范围，再比较效果

1. **取目标。** 合同冻结后，由 Doctor 补充实际环境与基线，不改写合同。查询键包括算子语义、shape、输入/累加/输出 dtype、mask、指标范围与统计窗口、版本、设备、布局和可调项。没有实况时只能预览，不能标成已匹配的性能先验。
2. **先授权再检索。** 先过滤团队、仓库授权、撤回与材料等级。模拟记录不进生产查询。未授权记录连标题、命中数和排除原因都不返回。对有权查看的记录，列出不兼容字段；`excluded` 是过滤原因，不是第五种覆盖等级。
3. **按变化检索。** 比较完整参考、方向和依赖。不同计时范围或算子语义不作性能对照；通信策略需匹配拓扑。分别查效果与约束，再合并展示。组合没有消融证据时只归到组合。按[0003](0003-pallas-kernel-vertical-slice.md)区分 `covered`（可建议起点）、`partial`（只给方向）、`null`（有相应观察但信号不可读）与 `unobserved`（无对应观察）。同等级正反冲突展示双方，暂停数值推荐。
4. **记录选择。** 在可用范围内按信号、证据等级和环境距离排序；同分按稳定 ID。展示来源 Work、差异、反例、需复测项。采用时检查当前授权和版本，生成新 Candidate，按 [0002](0002-work-contract-and-runtime.md) 去重。当前测量推翻先验时，记录新观测和作用域，不把旧任务改成失败。

## 5. FOW 设计：把一条经验拆成可复用的判断和操作

[0014 的 Job 1726](0014-flex-workbench.md) 是一个适合做回归测试的反例。[逐组结果](screenshots/0.7/job-1726.json)中，切换 `predicated_dispatch` 后，Host 从 37.087458 降至 36.825591 ms，主核从 34.252576 变为 34.253196 ms。主核比值约 0.999982×，没有显示提速；缺少独立噪声依据也不能宣称有显著退化。它测的不是 `heads=16 → 12`。

若乙要优化相同分组下的 `heads`，工作台应给出以下四种不同输出：

| 乙看到的对象 | 例子 | 允许产生的后果 |
|---|---|---|
| 经验 | 历史控制变量为 `predicated_dispatch`，Host 与主核变化方向相反 | 作为历史回放反例；单凭此记录，`heads=16 → 12` 仍是 `unobserved` |
| 技能 `flex/read-kernel-pair@1` | 触发：Packed16 主核目标。先核对输入、环境和事件，再算同作业主核总时间比。反例：Host 变快而主核未变快 | 为提案者解释指标选择，引用来源和反例。没有执行或签发权限 |
| 登记节点 `flex.compare@1` | 输入为已授权的两侧 JSON、XPlane 和请求清单引用；输出逐组计时、主核比、Host 比、原件摘要或明确拒绝原因 | 可从现有 [`compare()`](../fow/packed/metrics.py) 提取只读能力。解析历史材料只产回放结果，不能签发新 TPU 测量 |
| 新候选 | 若另有依据选择 12，联动设置 `dma_heads/q_compute_heads/kv_compute_heads` | 记录为一个参数组合，进入新试验；不能把联合收益分别记给三个开关 |

**发布技能。** 提交 `SKILL.md`、适用条件、所需输入、判断步骤、反例和来源。用已知正例、1726 反例和缺字段样本做离线检查，另留不进入提示词的评测样本。通过后发布不可变摘要；失败保留上版。记录实际加载的章节和采纳理由，区分“看过技能”和“技能改善了结果”。

**发布节点。** 第一版只给 [0007](0007-pallas-domain-protocol.md) 允许的 Pallas 操作命名，登记输入输出 schema、实现摘要、支持的 profile、资源权限、副作用、可产出的证据类型及失败处理。`WorkflowRevision` 固定定义版本，每次调用单独记输入、调用者与输出；涉及设备的执行再绑定 attempt 和租约。只读解析可以重算，提交作业或写 review ref 结果不明时先核对。停用版本禁止新调用，保留旧调用的解释依据。技能不能通过声明工具名获得额外权限。

## 6. FOW 设计：怎样验收“另一个人用上了”

先验证**数据链正确**，再评估**检索能否节省搜索预算**。下表是建议用例，未作为本次调研的通过结果。团队发布仍按 [0006](0006-acceptance-and-delivery.md)、[0007](0007-pallas-domain-protocol.md) 和 [0008](0008-execution-isolation-and-release-gate.md) 执行。

| 场景与操作 | 可核对的通过条件 |
|---|---|
| 甲完成一次有可信对照的 Work A，乙新建 B 并采用建议 | 从 B 的 `SearchDecision` 反查命中版本、A 的两侧收据及原件；B 只新增待测候选。两客户端重连后看到相同版本，B 的成绩只来自 B 的新 attempt |
| 重发同一收据、补传不同内容、旧租约迟到 | 一次观测只计一次；冲突及迟到件可审计，不改变排名或重复派单。重建索引后同一快照和策略复现同一排序 |
| 换框架、换互联、加入噪声内结果和同级相反结果 | 分别看到不兼容、拓扑差异、`null`、冲突双方。1726 回放不能给 12 头打分；主机失联不能产生 VMEM 约束 |
| 第三人跨团队查询，或乙在打开结果后被撤权 | 列表、搜索计数、原件下载、缓存、模型请求和采用接口均不泄露或使用失权记录 |
| 升级技能时删掉反例，或节点返回不兼容 schema | 回归失败，不激活新版；旧 Work 仍能定位所用版本。只读节点不能触发设备作业，普通成员不能通过技能批准写入 |
| 初筛通过，换输入独立复测失败；或已批准但写入回执中断 | 前者保留失败理由，不发布正向先验；后者留在 `APPLY_UNKNOWN`，核对目标 ref 和回检后再判定。撤销后新查询不再推荐，旧决策可追溯 |

**验证是否值得用。** 预先冻结任务集、目标阈值、基线、预算、策略和种子，比较无历史、所有授权且合格的历史、按适用性选择的历史。按来源 Work 及其派生物切分，连技能示例、模型摘要和缓存一起过滤，避免评测答案回流。对每组记录首次通过目标与噪声门的试验序号、TPU 时间、模型成本、最终独立复测增益和失败成本。预算内未达单列；不要只对成功任务取平均。若要单独评估技能，固定经验和节点版本，仅切换技能。没有这些对照，命中率高只能说明用得多。

**当前交付位置。** [0014](0014-flex-workbench.md) 记录了历史回放和本地提案；[Flex `finish()`](../fow/packed/campaign.py) 的复测记录明确写 `trusted=False`。建议先让两位成员完成“来源可查、反例可见、采用后待测”的只读检索与提案流程。生产正例需要登记执行器的新 TPU 收据、换输入复测、审批和 review ref 回检；本地 `exported` 不能填补这些步骤。

## 资料版本与未获取材料

- [arXiv 提交记录](https://arxiv.org/abs/2611.11558)为 2026-11-08 的 v1。本次核对 22 页 PDF 和[源码归档][repo]，SHA-256 均与 [0009](0009-infrarsi-deep-dive.md) 一致；ZIP 注释为 `512f8ea784054f4ca3331d03cc6589267a4cbdf5`，逐文件与本地解压内容比对无差异。[作者博客](https://infrarsi.github.io/?lang=zh#results)与[固定页面源码][blog]用于核对表 5，属同组实验，不算独立复现。
- B 站[熊二等兵的论文解读](https://www.bilibili.com/video/BV1TdWL6WE2e/)发布于 2026-11-11，时长 15:12。核对了[视频元数据与简介](https://api.bilibili.com/x/web-interface/view?bvid=BV1TdWL6WE2e)，简介概述训练加速、验证和迁移，发布时写代码尚未公开。当前可查固定源码。[播放器接口](https://api.bilibili.com/x/player/v2?bvid=BV1TdWL6WE2e&cid=43505159178)本次返回空字幕列表。未获取可核验的逐段音视频或作者团队官方 B 站讲解；第三方简介仅作线索。
- 未取得表 5 三组完整逐次原始训练日志、表 6 全部历史收据或作者内部团队服务资料。本次执行的是种子统计和检索复算，没有复跑 GPU 训练、新 TPU 作业或多人服务验收。

[repo]: https://github.com/TokenRhythm/InfraRSI/tree/512f8ea784054f4ca3331d03cc6589267a4cbdf5
[flow-write]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L853-L867
[write]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/runs.py#L147-L268
[load]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L300-L347
[learned]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/learned.py#L34-L104
[seeds]: https://github.com/TokenRhythm/InfraRSI/tree/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/seed
[seed]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/seed/infrarsi-h200-megatron-2026-10.jsonl
[seed-loader]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L674-L679
[derive]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/pack.py#L152-L200
[h20]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/seed/h20-harvest-2026-10.jsonl#L94-L110
[h200]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/seed/h200-harvest-2026-10.jsonl#L61-L65
[mech]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/data/mechanisms.yaml#L26-L27
[rank]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L351-L418
[level]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L279-L297
[coverage]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L389-L449
[flow-read]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L675-L700
[plan]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/runs.py#L21-L57
[seeding]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L596-L674
[bcomp]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L570-L625
[home-packs]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/xfer.py#L398-L420
[xfer]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/xfer.py#L135-L239
[map]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/xfer.py#L453-L482
[absorb-call]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/wcs.py#L500-L514
[absorb]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/wcs.py#L222-L239
[memory]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/agent/memory.py#L1-L123
[context]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/agent/context.py#L227-L260
[skill]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/skills/learn-optimization-skills/SKILL.md
[check]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/rsi/selfcheck.py#L49-L164
[reflect]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/rsi/reflect.py#L130-L180
[format]: https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/docs/specification.mdx#L8-L46
[disclosure]: https://github.com/agentskills/agentskills/blob/83021e2be457a9b6679148719c1f6074f0ad975e/docs/specification.mdx#L216-L247
[mlrun]: https://github.com/mlflow/mlflow/blob/b67ca2ce01ea3b4849e63cc639423f7da9a68fee/mlflow/tracking/client.py#L3996-L4030
[mlartifact]: https://github.com/mlflow/mlflow/blob/b67ca2ce01ea3b4849e63cc639423f7da9a68fee/mlflow/tracking/client.py#L2846-L2870
[optuna]: https://github.com/optuna/optuna/blob/9fa7c90e431008144a828c90b4e09c5a347df06e/optuna/study/study.py#L843-L923
[argo]: https://github.com/argoproj/argo-workflows/blob/8f575eb7ae40d50c9bccc5d106e6c777d1c9c24d/docs/workflow-templates.md#L145-L168
[wrapper]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/harness/node_wrapper.py
[ext]: https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/ext/common/node_ext.py
[blog]: https://github.com/infrarsi/infrarsi.github.io/blob/867858c3fd12f071d9a8ac7057a0445570e658ad/index.html#L1871-L1940
