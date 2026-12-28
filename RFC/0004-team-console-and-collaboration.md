# RFC-0004：团队面板与协作数据模型

状态：团队产品目标；当前运行概览只显示本机 SQLite，未连接在线成员。

## 1. 团队一等公民

FOW v2 不是个人本地工具。所有 Work 的可见性、Agent 分配、资源占用、审批和经验库都属于 Team scope。

桌面端是控制台和执行入口；服务端是团队投影和权限真相。开发阶段可以用本地 SQLite 模拟同一接口，不能把个人 preferences 当作团队数据模型。

## 2. 面板信息架构

### Home

Active Work、Waiting for approval、Failed / blocked Work、当前成员和 Agent 占用、TPU / benchmark 资源占用、最近验证经验。

### Work

Contract、Graph / Trial lanes、实时阶段、候选排名、Evidence、Approval、Apply / Reconcile。

### Experience

按 [环境与负载适用条件](0003-pallas-kernel-vertical-slice.md) 过滤并显示命中或排除原因；展示正向经验、负向经验、适用条件和失败边界、来源 Work 和 receipt。

### Team

成员、当前 Agent、正在执行的 Trial、最近活动、权限和审批角色。

## 3. 权限

至少区分：

- `viewer`：查看 Work、证据和经验；
- `contributor`：创建 Work、提出候选和上传证据；
- `operator`：运行和取消 Trial、占用计算资源；
- `approver`：批准 apply；
- `admin`：管理团队、资源和策略。

“可以运行 Agent”不等于“可以应用代码”。

## 4. 数据模型

```text
Team
Member
RepositoryBinding
Work
WorkContract
WorkflowRevision
Candidate
Trial
Evidence
Approval
Experience
Presence
ResourceLease
AuditEvent
```

关系：

```text
Team 1─N Work
Work 1─1 Contract
Work 1─N WorkflowRevision
Work 1─N Candidate
Candidate 1─N Trial
Trial 1─N Evidence
Work 1─N Approval
Trial / Work 1─N AuditEvent
Trial → Observation；经实际写入与回检 → AppliedExperience
```

## 5. Local Agent 接入

本地 Codex、Claude 或其他 Agent 不需要在 FOW 里复制配置。它们通过统一的 Local Agent Bridge 接入：

```text
FOW CLI / MCP / localhost bridge
  ↓
claim scoped proposal request
  ↓
receive contract + context
  ↓
submit config / patch + UntrustedEvidence
  ↓
Team Service validates → registered harness runs → verifier checks receipt
  ↓
FOW updates team projection
```

提案请求绑定 team_id、work_id、proposal_request_id、contract_digest、agent_run_id 和 idempotency_key。候选准入后再分配 trial_id，不要求提案者预先知道它。外部签名仅说明提交来源，不能替代已登记测量程序的记录。

## 6. 断线和恢复

- 所有重要变更使用 append-only AuditEvent；
- Trial 状态由服务端持久化；
- 桌面端断线后重新订阅 Work projection；
- Agent 进程崩溃后由 lease recovery 处理；
- 不能把浏览器内存中的流状态当作事实；
- 团队面板以服务端 projection 为准。

## 7. 评审后的团队边界

团队面板应能从成员或 Agent 查到其负责的 Work、当前尝试、资源与最近心跳；失联显示最后更新时间，不继续显示为在线。团队面板的核心是 Work、SearchGeneration、Candidate、Trial、Receipt、Approval、Experience 和 AuditEvent。桌面端只提交命令和消费 projection，Team Service 才是 committed lifecycle 的唯一 authority。
