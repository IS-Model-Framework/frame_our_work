# RFC-0013 · 从目标到下一阶段：本地工作台的实际运行路径

2026-12-27 · Windows 便携版 0.6.0 · [操作指南](../README.md) · [与上游的责任边界](0012-infrarsi-architecture.md)

## 一次运行中，谁有权作决定？

演讲第一张图把输入、优化循环、交付物和运行环境分开。工作台沿用这种划分，但不把组件名称当作已具备的能力。

| 用户操作 | 当前执行者和已保存事实 | 不能推导出的结论 |
|---|---|---|
| 新建、冻结 | [合同](../fow/runtime.py)固定工作负载、参考配置、目标降幅、预算、执行环境和允许的参数。CPU 第二阶段额外绑定上阶段摘要。 | 自然语言目标不能授权任意代码或改变验收规则。 |
| 单步、开始、暂停 | [本机执行器](../fow/executor.py)调用 `advance(work_id, version, proposal)`；一个事务只提交一次基线、一次候选选择、一次测量或一次复测。 | 本机串行测量，不是分布式调度或 TPU 租约。 |
| 选择候选 | [搜索策略](../fow/search.py)优先考虑合同匹配的外部提案、经验和多起点，再围绕最快合格项做离散邻域搜索。每轮保存来源、父候选、改动、失败项、去重和预算。 | 不是完整 B-Comp；没有贝叶斯代理、自动代码改写或模型自训练。 |
| 执行和观察 | [CPU 执行](../fow/adapters/cpu.py)生成计时与误差；[模拟器](../fow/adapters/pallas.py)生成模拟记录。下一轮只从 `measured` 选父配置。失败及各参数不低于该失败组合的候选降序排到后面。 | `failed` 的延迟不进入曲线和性能排名。失败邻域是启发式，不是已证实的因果归因。 |
| 复测、确认、归档 | 服务端重新测基线和候选；通过后只能确认当前合同的获胜项。归档写 `local_cpu` 或 `simulated`，下次需匹配 scope 后再测。 | `trusted=false`。不同输入的本机复测不是独立可信执行器；确认人是本机身份，不代表团队审批。 |
| 查看、复制运行清单 | [HTTP 接口](../fow/api/http.py)返回已提交的合同、决策、候选、试验、复测和确认快照，带内容摘要。界面不生成分数。 | 这是运行记录，不是可发布的 AgentPack。没有 Apply、Git 写回或回滚。 |

**执行边界。** 桌面使用 `POST /api/v2/works/{id}/step` 和 `start`，请求携带 `version`，旧版本返回 409。`start` 先同步提交一步，再由服务线程逐步执行；步间留 450 ms 供观察、暂停，不计入采样。`GET …/progress` 仅读取当前任务与本机执行器状态。`pause` 等当前步骤提交后停止。退出不自动重启任务；重开读取最后一个提交点，继续时不再测已写入的候选。后台步骤异常会回滚本步并另写 `interrupted`。当前运行中标识仅在进程内，SQLite 负责已完成步骤，不跨进程提供执行器租约。旧 `/simulate` 同步入口只接受模拟任务。

**预算边界。** `trials_used` 是已为配置保留的名额；上方的试验进度是已实际返回的条数。两者不同意味着本轮还有待测项。初测用完预算后按通过候选的耗时升序复测，每次检查一组；遇到第一组通过即停，没有则 `no_winner`。基线、参考计算和复测不计入初测预算。

## 第二张图对应哪部分？

先打通小规模的真实继承，不给模拟器贴上「整层」标签。实际运行两段：

1. 单头 FP32 Attention，Q/K/V 均为 `[1024, 64]`，计算 `softmax(Q @ K.T / 8) @ V`。优化查询行分块 `tile`、是否打包 K 的转置 `pack`、是否原地处理 softmax `inplace`。基线是单块、非原地、不额外复制转置。计时包含分块、临时分配、布局整理、softmax 和矩阵乘法。
2. 从**已归档**的 CPU 第一阶段创建新合同。服务端查出并冻结源任务、候选、合同、复测摘要及配置。基线和每一组候选都实际调用相同的 Attention，再乘 `[64,512]` 权重。比较投影列宽、分块后立即投影还是先物化完整中间结果、是否打包投影权重。新合同用整段耗时验收，不复用上一阶段的数字。

这只验证了「上一阶段的实现成为下一阶段的固定输入」。没有接多卡通信、MoE、完整模型层、负载路由或图回放。要接 Pallas，需建立真实 workload、绑定代码版本和设备、独立执行正确性与计时，见 [0007](0007-pallas-domain-protocol.md) 和 [0008](0008-execution-isolation-and-release-gate.md)。

## 首次构建：为什么没选初测第一？

[原始清单：CPU Attention](screenshots/0.6/attention.json) · [候选分支](screenshots/0.6/04-branches.png) · [复测样本](screenshots/0.6/05-verify.png)

Windows 11，NumPy 2.4.1。初测固定 seed 1701，以 FP64 参考检查 FP32 输出（`atol=2e-5, rtol=2e-4`），通过后计时 5 次，取中位数。初始基线 11.1281 ms。8 次试验分 3 轮：第 1 轮最快 #01，第二轮把 `pack` 从 0 改到 1 得 #05，第三轮围绕 #05 测另两组。

复测换 seed 2402，重新检查基线与候选输出。按轮次交替先后顺序，计时 7 对。令 B、C 分别为基线与候选耗时中位数。合同目标是 `C/B ≤ 0.90`；另要求 `B/C − 1 > exp(2σ) − 1`。这里 σ 取 7 个配对对数比 `log(bᵢ/cᵢ)` 的中位绝对偏差乘 1.4826，是本机策略，不是上游的 pooled estimator。单位为 ms。

| 试验 | 初测 | 复测 B | 复测 C | 延迟降幅 | 加速幅度 / 噪声门槛 | 处理 |
|---|---:|---:|---:|---:|---:|---|
| #05 | 4.6510 | 8.5564 | 4.9869 | 41.72% | 71.58% / 88.87% | 降幅够，但噪声过大，继续检查下一组 |
| #01 | 4.6623 | 8.8666 | 4.8878 | 44.87% | 81.40% / 20.70% | 通过；人工确认归档 `tile=64, pack=0, inplace=1` |

[第二阶段清单](screenshots/0.6/attention_projection.json) · [继承和未达标界面](screenshots/0.6/06-inheritance.png)。把 #01 固定后重新测 Attention 加投影，初始基线 7.0685 ms，验收目标降低 15%。初测最快 #08 为 5.8860 ms，但该组新鲜配对的基线为 5.9536 ms，候选为 6.2436 ms。8 组复测均未达标，未归档。这里的首轮优化数字仅描述该次本机运行。

## 可复验材料

- 测试见 [执行与继承](../tests/test_experiments.py)、[合同边界](../tests/test_simulation_gates.py)、[原生窗口](../tests/run_webview.py)。用 [README 的命令](../README.md#构建与复验) 重跑。54 项 pytest 通过。单测中的稳定计时替身仅用于验证状态转换，上面两份清单由实际 EXE 产生。
- Windows WebView2 对临时数据库跑过 [新建](screenshots/0.6/01-create.png)、[基线](screenshots/0.6/02-baseline.png)、[暂停](screenshots/0.6/03-paused.png)、退出和重开续跑、[曲线](screenshots/0.6/04-trace.png)、人工确认与继承；另测 [手动提案](screenshots/0.6/07-proposal.png)、[模拟失败反馈](screenshots/0.6/07-feedback.png)、[未达标](screenshots/0.6/09-no-winner.png)、[工作区](screenshots/0.6/10-workspace.png)、[窄窗口](screenshots/0.6/11-narrow.png)。
- 上述首次测量的 EXE SHA-256：`18B3F72CBA999529DA81477DA8D38B17DFA897C30C22C95908F2989DA9A75470`。本地构建，不更新旧安装器。

## 最终交付版复验

便携版 `packaging/dist/windows/frame-our-work.exe`，SHA-256：`7B5F1294096A3E47796067AC0FAB6BF41196695F22EB312A87476CD1CF0212B9`。修正了查看其他候选时的确认提示。用新临时库重新启动 EXE，WebView2 验收通过，包含暂停、关窗、重开续跑、手动提案、归档、经验复用和未达标分支。以下数据来自第二次运行，不与上面首次测量混用。

1. [新建任务](screenshots/0.6-final/01-create.png) → [搜索轨迹](screenshots/0.6-final/04-trace.png) → [候选分支](screenshots/0.6-final/04-branches.png)。#04 从 #01 只改一个参数，`tile` 从 64 增至 128，`pack=0, inplace=1` 不变。初测中位数由 5.2174 降至 4.6918 ms。选中 #05 查看详情时，确认按钮仍指定已通过复测的 #04。
2. [配对复测](screenshots/0.6-final/05-verify.png) · [Attention 清单](screenshots/0.6-final/attention.json)。#04 换输入后基线 8.8948 ms，候选 5.1492 ms，降幅 42.11%，超过合同所需的 10%。加速幅度 72.74%，超过噪声门槛 25.11%。确认后归档。
3. [第二阶段](screenshots/0.6-final/06-inheritance.png) · [Attention + 输出投影清单](screenshots/0.6-final/attention_projection.json)。固定 #04 再加入投影。初测最快的 #06 复测时从基线 6.0581 ms 变为 6.4699 ms，反而慢了 6.80%。其余 7 组也没有达到 15% 降幅，状态为 `no_winner`，确认记录为空。
4. [Pallas 模拟器的失败反馈](screenshots/0.6-final/07-feedback.png)单独演示参数超限后的选择，不计入两阶段 CPU 结果。

两次运行的四份清单均已重算 `work`、合同和各条证据的摘要，并核对第二阶段的父任务、合同、获胜候选和复测摘要。摘要能检查记录一致性，不是独立执行签名。
