# RFC-0009：InfraRSI 如何决定下一次试什么

**结论：FOW 选对了产品对象，但还没移植搜索器。** 用户提交的是一个可以被证明或否定的优化目标。图记录试过什么、依赖什么；真正产生下一批工作的，是读取历史测量、约束和剩余预算的控制器。论文的两个反馈循环分别发生在一次搜索之内、不同任务之间。

## 证据范围

- [论文 v1，2026-11-08，22 页](https://arxiv.org/pdf/2611.11558v1)，PDF SHA-256 `D6F235002E94B2B84A0BCC45BB36538D08E4B3C029CF244BB665A039B08445C2`。引用按正文节号和表号定位。
- [TokenRhythm/InfraRSI，提交 512f8ea784054f4ca3331d03cc6589267a4cbdf5](https://github.com/TokenRhythm/InfraRSI/tree/512f8ea784054f4ca3331d03cc6589267a4cbdf5)，下载归档 SHA-256 `20FBBC7B223F787C07EA626689F7B3E25268649F6B501AFE0775EA85CA1AE50B`。下文源码链接固定在此提交，不跟随 main。
- 本文沿源码对读，不声称复跑了作者的训练实验。原始训练日志未随材料完整提供。审查边界和原规格反例见 [独立审查](0010-spec-review.md)。[桌面版能力和实测](0011-implementation-and-acceptance.md) 单列。

## 1. 一个跑得更快的候选，为什么还不能交付？

假设 Attention 原来耗时 10 ms，目标降低 10%。有人交来一个 8.8 ms 的结果。先问：是不是仍在处理相同长度、mask、精度和输出？是否等设备执行完才停表？基线是不是测在另一台繁忙的设备上？任一项不清楚，8.8 都只是线索。

论文 §3 和 Appendix A 的做法是让受控测量程序采集事实，由验证器按合同重新判断，而非让写代码的 Agent 选计时区间、报告一个分数。[常规验证与晋级验证](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/verify/verifier.py#L459-L540) 分开。先判断这次测量能不能参与搜索；再判断交付结果能不能复现。快速探测、完整试验、独立复测三类记录不能互换。

§4.1 有两个容易混淆的门槛：

1. 去掉 warmup 后，用稳定窗口的均值评定最终性能；搜索内部还用中位数、分半统计来减少尖峰的影响。用基线重复运行及分半差异估计配对对数时间噪声 `σpair`，考虑窗口白噪声下界。`max(0.02, 2σpair)` 用于判断值得探索的参数与停滞，**不是统一的交付门槛**。
2. 复测时在相同条件下紧邻地跑新基线 `B` 和候选 `C`。比较的是 `B/C − 1 > exp(2σpair) − 1`。[源码](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L279-L364) 在实测分支加入新配对和白噪声下界，也保留固定噪声分支。FOW 再要求 `C/B ≤ 1 − 目标降幅`。**延迟降幅和加速比不是同一个数**。

例：新基线 9.6 ms、新候选 8.8 ms，延迟只降了 8.33%，相对加速为 9.09%。即使高于噪声，也没有满足 10% 的合同。不能拿原来的 10 ms 凑出 12% 降幅。没有合格者就保留基线，报告交付加速 1.00×，不批准、不写代码。

## 2. 从入口跟到下一次试验

| 入口或状态 | 固定提交中实际发生的事 | 对 FOW 的约束 |
|---|---|---|
| [autopilot.default_strategy](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/autopilot.py#L277-L289) | `optimize` 有模型时默认 B-Comp；无模型走 `auto` 解析，不代表每次都执行论文策略 | 显示实际策略与模型来源，不用模型名代替策略版本 |
| [run_project](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L575-L762) | 基准运行、校准、经验选择、预算和策略上下文，随后才开始搜索 | 先有可信基线；不能把本机支持的字符串当作硬件实测 |
| [Engine._loop](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/engine.py#L727-L786) | 预算检查 → 生成选项 → 去重并反馈 → 选择一个 → 保存 pending → 评估 → `observe` → 保存状态。恢复时优先处理 pending | 产生多个建议不等于同时执行多个候选。先做可重放的串行搜索 |
| [BComp.observe](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L1390-L1423) | 更新失败、停滞、探测和各起点的状态；重复建议与已消耗的完整试验分开记录 | 下一轮要能解释哪条观测改变了方向，不能只追加一份新 prompt |
| [晋级与写回](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/flow.py#L837-L873) | 从有效且快于参考的候选中按序复测，默认最多 3 个；再按策略回写经验和报告 | 复测失败可回退；全失败是正常终点。上游写回不是等到 Apply 才发生 |
| [finish](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/finish.py#L1-L13) 与 [apply](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/project/apply.py#L93-L108) | `finish` 从落盘记录重新晋级，不继续搜索，也不回写经验；`apply` 默认给 diff，显式写入才检查冲突、可选新分支并写文件 | 恢复搜索、仅复测、实际写入是三种命令。多人审批、目标分支条件更新和写入中断核对由 FOW 另做 |

## 3. 搜索为什么不是多问几次模型

**起点有不同职责。** §4.1 选三类完整配置：最相似的已验证历史配置、至少在一个高影响参数上不同的高先验配置、合法空间中的随机配置。这样能区分历史迁移是否有用、模型判断是否准确和搜索是否困在局部。源码中 [起点会因重复、限制或预算而推迟或跳过](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L527-L614)，不是固定写死三条参数。

**时间与内存需要两套观测。** [时间模型](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/wcs.py#L265-L307) 对相对基线的对数增益做贝叶斯线性回归，特征包括不同于参考的参数值、验证过的补丁及使能组合。Cholesky 用来解这个模型，不是另一种搜索算法。阶段占比给预测设置上限：即使把占 20% 的阶段完全消除，其他不变时最多也只是 `1/(1−0.2) = 1.25×`（论文引用 [1]，Amdahl）。

[内存账本](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/ledger.py#L280-L334) 将可测峰值当点观测，将 OOM 估计需求当下界，将内存抖动当区间观测，使用删失回归（论文引用 [40]，Tobin）。例如设备只剩 2 GiB，但下一次请求 3 GiB：能推断当时容量不足，不能将本次记录当成真实峰值或虚构一条很慢的时间。数值不合格也可能留下内存观测，但不能交付。TPU 上必须把 VMEM 编译失败、HBM 不足、未分配设备分开，后者不提供候选内存约束。

**利用反例改变方向。** §4.2–4.3 和 [反向探测、跳出局部、参数组合](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L769-L942)、[修订先验](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/search/bcomp.py#L1191-L1259)：模型不看好、但不确定性很大的重要参数值得反向试验。高收益组合若超内存，尝试配上节省内存的设置；多次失败后重新估计模型先验。停滞时扩大重要参数的改动距离，而不是在次要开关上重复消耗预算。多个小补丁叠加后仍是全新候选，必须完整重测。

映射到 Attention：大 tile 配深流水若触发 VMEM 超限，保留大 tile、降低流水深度是一个**待测假设**；若错误来自 mask 边界，优先回查索引与尾块，不该因此降低整类 tile 的内存优先级。当前 FOW 仅按已通过配置的距离和失败邻域排序，不能做这种机制级归因。

## 4. 历史经验和个人 Agent 应该怎样进入系统

论文 §5 表 3 给出反例：同一 `tp=2` 在 H20 上为 +24%，H100 上为 −4%。上游先建立 [环境指纹](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L158-L203)，按 [机制适用性、可读性和环境距离](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L351-L417) 筛选，再用 [经验计划](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/store.py#L597-L664) 初始化搜索。框架不匹配直接排除，通信与并行配置对拓扑比普通 kernel 更敏感。新环境实测优先于历史估计。

论文 §5.3 强调通过检查的经验；[源码写回](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/infrarsi/experience/runs.py#L163-L260) 还记录参考、完整观测及部分 OOM 探测，排除在晋级时被否决的成功观测。**一个经验包不等于一个已合并补丁。** FOW 将原始观测、可复用约束、可迁移先验和已应用的经验分开保存。

[上游随仓库提供的 Agent Skill](https://github.com/TokenRhythm/InfraRSI/blob/512f8ea784054f4ca3331d03cc6589267a4cbdf5/agent_skill/infrarsi-optimize/SKILL.md#L8-L70) 是最值得借鉴的入口：主会话和人对齐合同，搜索器提具体问题，独立上下文的子 Agent 只回答当前问题。时钟、预算和晋级留给执行引擎。FOW 对应的接口应为「领取一次提案请求 → 读最少上下文 → 回传配置或补丁摘要 → 服务端校验并评测」。用户保留个人工程和记忆，团队只共享明确提交的材料。今天可用的是手动 JSON 和本机 Ollama 请求接口，不是该 Skill 或自动桥接。

## 5. 论文实验能证明到哪里

| 证据 | 原文结果 | 不应推出的结论 |
|---|---|---|
| §6.1 表 4 | 四个 GPU 训练负载分别 1.73×、2.75×、1.55×、1.51×，几何平均 1.83×，平均 MFU 17.4% → 30.0% | 不是单个 Attention kernel 的收益，更不是 TPU 数据 |
| §6.2 表 5 | Qwen3.5-9B、8×H100：冷启动和全部合格经验均 1.70×，跨 SKU 组 1.82×；后者第 9 次、2.97 GPU·h 达到试验所用峰值对数增益的 90% | 不支持“历史越多越好”；未达到阈值的组是截尾数据，不能填零 |
| §6.3 表 6A、附录表 8 | 离线矩阵 40/40；历史 1,212 次中拒绝 400，39 次只靠数值层拦下 | 离线判定不等于硬件复现；去掉精度比较会留下假赢家 |
| 表 6B | 同一 H100 负载，严格/默认/宽松训练 loss 容差分别 1.70×/1.74×/1.75×，固定 2% 噪声组 1.72× | 不是所有搜索组件的逐一消融；训练 loss 的 3% 不能作 BF16 输出误差阈值 |

下一步先验证一件事：同一固定 Pallas 工作负载在相同设备上，能否稳定地区分原版、故意错误的候选和真正更快的候选。再用等预算对照实验判断搜索策略是否改善结果。具体检查项见 [RFC-0007](0007-pallas-domain-protocol.md)，实验计划见 [RFC-0006](0006-acceptance-and-delivery.md)。
