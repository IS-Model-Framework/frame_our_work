# RFC-0008：执行隔离、团队 Authority 与 Release Gate

状态：Proposed / release-blocking

## 1. 执行隔离

Doctor、Trial、Verify 不能运行在 API 进程、桌面进程或共享 worker 内。每次 Attempt 使用 disposable worker：

- 固定 repository revision；
- 只读 harness、golden input 和 toolchain；
- 不挂载服务凭据；
- 不挂载其他 Work workspace；
- 默认拒绝网络；
- CPU / memory / TPU / wall-time 有上限；
- 超时后清理整个进程树；
- worker 退出后资源 quarantine；
- lease 过期后旧进程不能写入新 generation；
- worker 只能使用 `ExecutionBinding` 指定的 profile、workspace 和 artifacts。

正式试点必须明确隔离后端，不能让实现者选择“能跑就行”的共享 shell。

## 2. RepositoryBinding

RepositoryBinding 由管理员登记，至少包含：

- team_id；
- canonical repository id；
- allowed revisions / refs；
- allowed target paths；
- source mirror / checkout policy；
- apply target policy；
- credential scope；
- harness compatibility。

Contract 只能引用 RepositoryBinding ID，不能接受客户端传入任意路径、主机或 shell。

## 3. Team Service Authority

服务端是已提交 Work 生命周期的唯一 authority：

```text
Team Service
  ├── ContractSpec
  ├── SearchState
  ├── TrialAttempt
  ├── Receipt verification
  ├── Approval
  ├── ApplyOperation
  └── Experience promotion
```

桌面端只负责：

- 创建草案；
- 展示 projection；
- 发出命令；
- 订阅状态；
- 断线后重同步。

桌面端不能本地决定：

- Contract 是否冻结；
- Receipt 是否可信；
- Trial 是否成功；
- Approval 是否有效；
- Apply 是否完成。

## 4. Team Console 的产品边界

团队面板展示的是：

- Active Work；
- Search generation；
- Candidate / Trial 状态；
- 资源和租约占用；
- Evidence / Receipt；
- Pending Approval；
- Experience promotion；
- 审计事件。

“Agent occupancy” 不是核心产品对象。可以作为运行诊断字段显示，但不能成为团队协作模型的中心。

## 5. Projection 与断线恢复

服务端在一个数据库事务中提交：

```text
state mutation + audit event + outbox event
```

每个 aggregate 有 `version`，命令使用 CAS 和 idempotency key。桌面端使用 projection cursor：

- cursor gap：停止增量应用并请求 resync；
- reconnect：从服务端版本重新拉取；
- revocation：撤销 worker grant 和本地 session；
- offline：只能展示已知状态，不显示“本地已成功”；
- server restart：从持久化 Attempt / lease 恢复。

## 6. Release Gate

正式发布前必须通过：

### 隔离

- Trial 不能读取兄弟 Work workspace；
- Trial 不能读取服务凭据；
- 未授权网络访问失败；
- 超时后进程树和资源清理；
- 旧 worker 不能污染新 generation；
- 未授权 signer 不能伪造 passing receipt。

### 一致性

- Contract race 和 stale Doctor result；
- Candidate payload 替换；
- Attempt late result 和 fencing；
- SearchDecision replay；
- budget 原子 admission；
- lease expiry；
- no-winner terminal path。

### Apply

- stale target；
- crash-before / crash-after apply；
- two-Work apply race；
- unknown apply reconcile；
- duplicate apply prevention。

### 团队

- 两个客户端 projection convergence；
- permission revocation；
- cross-team denial；
- delegated worker authority；
- Experience promotion boundary；
- service / TPU restart recovery。

### 交付

- clean Windows install；
- no hidden development dependency；
- 如启用旧数据导入，验证中断恢复与回滚；否则验证拒绝写入旧库；
- restore drill；
- 不允许 seeded receipts、手工数据库编辑或未记录人工修复作为验收前提。
