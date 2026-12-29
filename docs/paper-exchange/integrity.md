# V8.3.2 与 V8.3.3 回归验收

[路线图](./roadmap.md) · [风险与结算](./risk.md) · [设备与弱网](./device.md) · [容量](./capacity.md) · [发布工作台](./release-workbench.md)

范围限定为离线模拟盘。评审编号对应同一轮 V8.5 预审。每一项都要核对最终可见状态，不能只看请求的 HTTP 状态。

## V8.3.2 交易一致性

| 编号 | 约束 | 主要回归依据 |
| --- | --- | --- |
| R01 | API 会话和后台任务保留原写入任期。新主公布任期后，旧主在途写入必须回滚。只读副本不取得写锁。 | `test_exchange_transaction_boundaries.py` 的接管、撤单和资产写入，`exchange_resilience.py` 的旧主在途请求 |
| R02 | 全仓部分保护成交后，余仓按事件时点结算资金费。保留强平优先级，盘口耗尽时等待可执行报价。 | `test_exchange_risk.py` 的稀疏行情与合成行情 |
| R03 | 以准备完毕的实时时钟复查 16 秒报价期限。跨行情时间片最多追加一次同步，仍不稳定则拒单。 | `test_exchange_command_boundaries.py` 的下单、改单、平仓与跟单准备 |
| R04 | 不可撤和拒单仍持久化此前已发生的成交。失败的改单不得单独留下撤销或触发对应的副本刷新。 | 同上，使用独立事务核对订单、持仓、流水与通知 |
| R05 | 原单查询保持只读。明确结束核对时由主节点锁定账户、钱包并重查回执。没有回执才持久化禁止迟到执行的记录。超时返回待核对。 | `test_exchange_transaction_boundaries.py`、`mobile-recovery.flow.ts`，覆盖在途、先结束后到达、未建钱包、重试与双设备查询 |

### 数据库与回退

停写后按[运维手册](./operations-resilience.md)迁移至 `venue_833_integrity`。选主事务同时写入 `exchange_work.writer` 和监督信息。普通写入在根事务提交前持共享行锁复核任期，现货快速路径把检查并入带回执的入账语句。心跳不更新任期行，避免正常写入与心跳竞争。调度器派生的工作也应使用当前交易服务的会话工厂。新增直连 SQL 写入时应显式核实其与选主事务的顺序。

原单结束记录按账户与请求号唯一保存，不产生交易流水。降级保留 `exchange_closed_commands`，旧应用写入流水时由数据库触发器阻止已结束的请求再次生效。重新升级后使用新应用的检查。旧版不能展示新状态，切换期间保持停写，不支持混跑两个版本的写服务。

## V8.3.3 验收证据与设备体验

| 编号 | 约束 | 主要回归依据 |
| --- | --- | --- |
| R06 | 日结摘要包含阻断状态和阻断天数。恢复对比须能识别仅状态发生变化的情况。 | `test_exchange_recovery_probe.py`、`test_exchange_acceptance.py` |
| R07 | 接管压力取服务端实测重叠。分别验证旧主在途写入被拒、历史回执重放、新主新单唯一入账。 | `exchange_resilience.py`、`test_exchange_release.py` |
| R08 | 从 CI 事件选取实际前版，读取其数据库版本，单独保留历史兼容往返。 | `test_exchange_adjacent.py`、`verify-paper-recovery.py` |
| R09 | 完成核账、并发覆盖和分场景延迟目标同时满足才通过。仅一次峰值或目标缺失不得放行。 | `test_capacity_acceptance.py`、`test_exchange_capacity.py` |
| R10 | 保留同步突发。另用独立进程执行固定到达率，统计迟发、积压、拒绝与完成并逐户核账。 | 上述容量测试及 `arrival`、`sustained` 两个实测场景 |
| R11 | 旧账户响应和迟到的消息列表不得覆盖本地已读结果，提醒偏好独立合并。 | `Messages.test.tsx`、`notification.flow.ts` |
| R12 | 按工作进程实例、版本和心跳时效核对预期数量。汇总心跳不能证明每个进程的构建号。 | `test_exchange_idle_consumers.py`、`test_exchange_soak.py`、`Venues.test.tsx` |
| R13 | Android 冷启动命中已安装的离线页时，恢复可用性后仅重新加载页面，不补发订单。 | `VenueSmokeTest.java`、`install.flow.ts` |
| R14 | 同一提醒每个已授权安装实例各提示一次，同一安装的多个标签页去重。 | `device.test.tsx`、`notification.flow.ts` |
| R15 | 改单预览切换时焦点留在对话框内，键盘可继续操作。 | `CommandLifecycle.test.tsx`、`experience.flow.ts` |
| R16 | 确认前显示含费用的冻结额变化，估算不能替代提交时的余额校验。 | 同上，覆盖增减冻结与精度 |
| R17 | 窄屏待核对栏参与正常布局，滚动和核对操作不遮住顶部导航与下单信息。 | `mobile-recovery.flow.ts` |

### 发布前仍需独立取证

按[现场计划](./site-release.md)填写工作进程数、目标机器和预算，重新采集 24 小时逐实例观测、真实接管、独立恢复机与部署版本回退证据。Android 模拟器不代表实体设备。按[移动验收](./mobile.md)复测冷启动、弱网重连、通知和跨设备查询。上述离线结果不授权开启交易所联调。
