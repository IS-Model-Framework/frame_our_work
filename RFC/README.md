# Frame Our Work · RFC 导航

**目标**：让团队在同一份合同下复查试验、失败原因和适用条件。**现状**：0.10 桌面工作区支持 Flex Attention、LLOScope 和 JAX 接口验收三个模板、独立阶段版本、思考强度目录、可交互工作图、自动沉淀的版本化经验和本地团队服务适配边界。任务与经验默认仍在本机，团队共享服务需按 RFC 0018 接入。

## 按问题阅读

| 问题 | 文档 |
|---|---|
| 向 IT 申请什么，个人凭据放在哪里？ | [内网试点与钉钉接入清单](0018-server-it-onboarding.md) |
| 模型切换如何交接？ | [思考强度与交接协议](0019-model-handoff.md) |
| 今天怎样打开、怎样给模型提案？ | [操作手册](../README.md) · [0.9 版本化阶段](0017-versioned-stage-contracts.md) · [0.8 工作区与验收](0016-template-workspace.md) · [0.7 Flex 工作台](0014-flex-workbench.md) · [0.6 实测、截图和运行清单](0013-local-experiments.md) |
| 如何把复测结果变成可复用节点，团队怎样管理？ | [0015 研究与取舍](0015-team-experience-research.md) · [0016 本机实现](0016-template-workspace.md) |
| 为什么是 Work 而不是节点编辑器？ | [0001 产品定位](0001-product-reset.md) · [0000 调研取舍](0000-research.md) |
| InfraRSI 的 Agent、执行器和验证器怎么协作？ | [0012 源码架构对读](0012-infrarsi-architecture.md) |
| 论文的搜索到底怎么工作？ | [0009 论文和固定源码对读](0009-infrarsi-deep-dive.md) · [0010 独立审查](0010-spec-review.md) |
| 合同何时冻结，为什么换方向？ | [0002 生命周期和搜索决策](0002-work-contract-and-runtime.md) |
| 怎样证明更快且没有少算？ | [0003 Pallas 目标负载](0003-pallas-kernel-vertical-slice.md) · [0007 测量与验证协议](0007-pallas-domain-protocol.md) |
| 怎样支持个人 Agent 和多人审批？ | [0004 团队面板](0004-team-console-and-collaboration.md) · [0008 隔离与发布门禁](0008-execution-isolation-and-release-gate.md) |
| 旧代码去了哪里，下一步做什么？ | [0005 退役记录](0005-migration-and-deprecation.md) · [0006 分阶段验收](0006-acceptance-and-delivery.md) |

## 读文档时区分三个层面

1. **上游事实**以 0009 标明的论文版本、固定提交和源码行号为准。上游优化的是 GPU 训练，不是 TPU kernel。
2. **目标协议**由 0002、0007、0008 定义；团队权限、独立执行环境、条件写入 review ref 是 FOW 设计。0010 保留修订前的评审意见，文中旧 RFC 行号对应评审时快照，不是整改后的行号。
3. **当前能力**以 0016、0014、0013、相应测试与打包截图为准。[0011](0011-implementation-and-acceptance.md) 保留为 0.5 历史记录。模拟结果只能归档为 `simulated`，没有通向团队审批或 Git 写入的路径。
