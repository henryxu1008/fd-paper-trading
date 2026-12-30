# V5.4 运行架构与 V5.5 恢复验收

[路线图](./roadmap.md) · [容器](./containers.md) · [Windows 备份与恢复](./recovery.md) · [账户与订单](./accounts-orders.md)

## 范围

一个行情实例对应一个回环 PostgreSQL 数据库、一个持有主锁的 API 和零个或多个候选进程。只有当选的进程能开放 HTTP、启动定时任务和行情。普通启动仍拒绝第二个调度器。Windows 默认内置对账消费，Compose 默认将对账和监控分离。候选进程需单独启动。进程接管不能解决整机停机、数据库丢失或网络分区，仍需独立备份和现场恢复验证。

外部交易所联调暂停。所有演练使用合成行情、一次性数据库或固定回报。真实账户、交易所模拟盘、目标设备、异机灾备和外部通知通道保留现场验收。页面中的“已核验”只表示对应的检查通过。

## 服务和写入边界

| 组件 | 负责 | 出错时 |
| --- | --- | --- |
| API 和 [APScheduler 3](https://apscheduler.readthedocs.io/en/3.x/faq.html) | 独立连接持有 PostgreSQL 会话锁，每次当选产生新任期。按业务游标撮合、结算和发布对账任务 | 失锁时拒绝新请求并取消在途调度。普通模式重新竞选，候选模式退出。先前任期的启用许可失效 |
| [PgQueuer](https://github.com/janbjorge/pgqueuer) 消费者 | 只接收模拟钱包对账。每个钱包仅一个待处理任务，每 2 秒检查一次，低于 256 条时按剩余容量分批投递，每批最多 128 个，单轮投递时间预算 1 秒，全库排队上限 512。独立消费者每轮最多取 20 个 | 取件、核对、保存检查点和确认共用一个 PostgreSQL 事务。连接中断会回滚，其他消费者可重新领取。业务异常短暂退避，耗尽后由未推进的游标重新发现 |
| 独立监控进程 | 只读查询服务汇总视图，检查数据库、调度、消费、积压、账务差异和还原待核验状态 | 每 5 秒检查，状态变化时输出固定原因的 JSON，数据库不可用也能告警。外部采集器另查监控进程存活 |

[PostgreSQL 行锁及 SKIP LOCKED](https://www.postgresql.org/docs/17/sql-select.html) 允许多个消费者竞争，队列使用持久表，队列日志由独立调度任务每 10 秒清理一次，保留 7 天。每轮最多 8 个短事务，每批最多 2,000 行，超过 2 秒后不再开下一批。通过 API 指标查看最老记录年龄 `paper_queue_log_oldest_seconds` 和累计删除数 `paper_queue_logs_pruned_total`，连续积压时同时检查写入率和数据库负载。后台对账检查允许重试。交易、改单和撤单不会放进重试队列。订单继续使用请求编号、账户锁、上游回报及原单查证。连接断开时，已发往交易所的动作可能已经生效，需要按原单核验。

## 启动与接管

在仓库根目录运行。使用现有启动器管理的回环练习库和匹配的验证器密钥。只向对应进程提供所需环境变量。不要在命令、脚本、日志或报告中填写密码或连接串。以下示例针对合成行情。独立公开行情实例使用自己的库，所有命令同时加 `--public-quotes`。

1. 用 `uv sync --locked --group paper-exchange` 安装依赖。在 `web` 目录构建 `npm run build:exchange`。首次启动或导入未标记的老库使用[常规启动器](./runtime.md)，确认升级完成后再停服。
2. 可用 `uv run python -m fd_paper_trading.paper_exchange.ops_cli status` 检查版本。所有独立命令只接受 `PAPER_DATABASE_URL` 指向回环、显式端口的 `paper_trading_local`。检查行情来源和版本。不要对日常练习库运行故障注入。
3. 如需同机进程接管，停掉普通 API 后，用相同的端口、库、行情来源和验证器文件，在不同的进程中各启动一次第一条命令。再用各自的登录权限启动消费和监控。仅使用内置消费时去掉两处 `--accounting-worker`，省略独立 worker。

```sh
uv run python -m fd_paper_trading.local_paper --exchange --standby --accounting-worker --port 38981
uv run python -m fd_paper_trading.paper_exchange.ops_cli worker
uv run python -m fd_paper_trading.paper_exchange.ops_cli observe --metrics-port 9124
```

候选进程每 2 秒竞选。取得锁后等待旧进程释放端口，最多等待 30 秒。接管后检查 `/health` 和管理后台，重新登录，核实原单、资金和自动计划。补充一个候选进程以保持冗余。不要把普通启动模式与候选模式混用。会话、缓存、限流和最近链路仍属进程本地。

## 监控与报警

管理后台显示主进程和对账心跳、已排队和到期未入队的数量、最长排队和超期时间、处理及失败次数。独立监控通过 `paper_checks_due`、`paper_checks_unqueued` 和 `paper_overdue_seconds` 提供到期总数、到期未入队数和最长超期秒数。队列为空时仍需检查这三个值。每个消费者按进程累计尝试数，和重试或完成回执一起提交。心跳单独更新，失联后仍能看到已提交的失败。受监控权限保护的 `/api/v1/exchange/admin/metrics` 和 `/api/v1/exchange/admin/traces` 复用 [Prometheus](https://github.com/prometheus/client_python) 与 [OpenTelemetry](https://github.com/open-telemetry/opentelemetry-python)。生产者只向队列传递内部生成的 traceparent。管理端可查看最近一次独立消费的链路和父子关系。链路历史有上限，消费计数与心跳用于监控，审计以账本和订单记录为准。

- 独立进程只在回环提供 `http://127.0.0.1:9124/metrics`，可用 `observe --once` 做一次检查。退出码 0 表示当前正常，2 表示有告警。监控输出不含订单、账户标识、凭据、异常文本和队列载荷。
- 主锁丢失、服务心跳超过 30 秒、队列最老任务或钱包超期超过 60 秒、对账差异或恢复未完成都会告警。先检查进程和数据库，再检查队列及账本。恢复时输出已解除的原因。不要通过清表来消除告警。
- 在同一网络空间用本地 Prometheus 以 `paper-observer` 作为采集任务名，每 5 秒采集。可加载[示例规则](../../docker/exchange/alerts.yml)，再按现场策略接入 Alertmanager。Compose 没有发布监控端口。独立采集端或外部存活探针负责发现监控进程自身退出。默认没有向第三方发送消息。

### V8.5 持续观测与分窗核验

**先区分采集器状态与数据状态。** `paper_service_poll_seconds` 记录最近一次检查时间，数据库读取失败也会更新。`paper_service_read_seconds` 只在数据库快照读取成功时更新，首次成功前为 0。采集端仍存活但连续读不到数据时，按示例规则检查监控角色权限、数据库连接、工作区和版本。`paper_active_workers` 与 `paper_unverified_workers` 记录活跃和未通过身份检查的进程数。读取失败时两者为 NaN，不能据此判定对账进程数为零。指标不包含进程编号与部署代号。

按[现场手册](./site-release.md)先固定部署身份和已批准的计划摘要。启动只读采样进程前同样设置 `FD_EXCHANGE_PLAN_DIGEST`，Compose 的 observer 会继承该值。采样启动时冻结摘要。计划、版本、工作区或数据来源发生变化时重新采集。无摘要、无分窗的报告可用于诊断，无法通过本版现场验收。

| 报告字段 | 核对方法 |
| --- | --- |
| `windows[].start_seconds`、`end_seconds` | 以首次采样完成为零点。24 小时分为 24 个一小时窗口。更长观测按整小时扩窗，最多 24 窗。 |
| `scheduled`、`samples` | 每个计划时刻只采一次，首窗包含零点，边界归前一窗。末尾不足一个间隔时也要采终点。24 小时每 5 秒合计 17,281 次。 |
| `first_ms`、`last_ms`、`max_lag_ms` | 记录相对起点的首次、末次完成时刻和相对计划时刻的最大延迟。最大延迟须小于一个采样间隔。 |
| `max_gap_seconds` | 同时核对单调时钟与壁钟。相邻采样间隔包含跨窗间隔，最长 15 秒。相邻或累计时钟偏差超过 2 秒会记录告警。 |
| `min_workers`、`max_workers`、`verified_samples` | 每窗进程数与预审计划相同，逐次匹配主锁、工作区、版本及对账进程。 |
| `processed_checks`、`failed_checks`、`leader_changes` 和队列峰值 | 跨窗延续计数差量和主锁切换。核对失败、计数重置和超时积压应先处置，再完整重测。 |

原始 JSON 仅留在私有目录。检查器按计划重算窗口和汇总，缺窗、漏采、错序或汇总不一致均无法通过。命令行 `missed` 显示漏采数量。漏采、采样延迟或间隔超限时返回 2，检查数据库响应及采样主机负载，禁止补写或拼接采样。短时演练和分阶段观测都不能替代目标实例连续 24 小时记录，采样命令成功也不代表已获发布批准。

**观测覆盖范围。** `missed` 统计监控采样遗漏。主进程内 APScheduler 因任务尚未结束而跳过下一次调度时，数据库心跳仍可能正常。另从受限管理指标按任务查看 `increase(paper_job_skips_total[5m])`，结合最长启动间隔、任务失败与队列延迟排查。留存现场时间序列与处置记录。

## 升级与发布回退

V8.7 引入 `venue_87_customer`。首次使用试用模式须提供独立空库和合成行情，并在 API、worker、observer 与运维命令中一致设置 `FD_TRIAL_ENABLED=1`。试用资格随 `exchange_venue.trial_mode` 固化，现有普通库升级后仍为普通库。配置与库不符时停止启动或操作。V8.9 将批次写入邀请记录，既有邀请归入 `default`。V9.0 增加[不可恢复的账户注销](./trial-privacy.md)。试用库禁止回退到不能识别注销状态的版本，恢复时使用相同试用模式与兼容身份权限的版本。激活备份将撤销暂存库中尚未消费的邀请和重置链接，恢复后需重新签发。下列跨版本回退流程仅适用于普通库。

[独立 Alembic 版本链](../../src/fd_paper_trading/paper_exchange/migrations) 使用 `exchange_schema_version`。未标记的 V1–V5.1 数据库首次运行兼容升级，随后使用 `venue_51 → venue_54 → venue_55 → venue_55_risk_quant → venue_552_archive → venue_553_replacements → venue_57_diagnostics → venue_58_history → venue_64_notifications → venue_651_operations → venue_70_spaces → venue_751_feed → venue_83_appeals → venue_833_integrity → venue_84_mobile → venue_87_customer → venue_89_feedback → venue_90_privacy`。V8.4 增加[现货快捷档位](./mobile-quick.md)和独立的 `exchange_mobile_quick` 表。回退时保留档位和修订号。V7.5.1 为消息建立未读汇总和事务触发器，为队列日志建立清理索引。初始化时会锁定消息写入并扫描历史，需在维护窗口内升级，回退仅删除这些派生对象。V7.0 增加[部署编号和策略成交索引](./workspaces.md)，回退保留两者。V6.4 新增 `exchange_notification_preferences`。相邻版本回退时保留该表，旧版忽略这些过滤规则。通用服务的版本表不参与。引导和变更在事务内串行执行。标记不认识、行情来源不一致或当前版本缺失基础表时停止启动。归档版本为已停止的个人策略添加归档索引。V5.5.3 给共享的 `orders` 表补充改单关联和唯一索引。本机回退保留关联。V5.7 在计划与交易所审计表添加可空的 JSONB 诊断列，旧记录不补填，版本回退保留数据。V5.8 在 `exchange_candles` 上添加可空的 `revision` 和 `recorded_at` 以及序列版本索引。回退保留列和已有批次，旧程序追加的记录在升级后仍标记为版本未知。独立部署的通用服务使用自己的 [Alembic 迁移](../../alembic/versions/e7845639a21f_order_replacements.py)，部署时先执行 `uv run alembic upgrade head`。

[组合风控与策略版本](./risk-strategy-versions.md)在 V5.5 发布后追加迁移。升级会暂停旧版未绑定版本的个人策略交易授权。回退保留规则、峰值、决策和版本记录，撤销受影响的执行授权。旧程序不会执行这些新增检查，也不会记录新的可复算信号。回退期间保持外部执行关闭，重新升级后先核实所有持仓、未结委托与历史缺口。

1. 停止 API 和所有候选进程。在停掉 worker 前排空对账任务，必要时重复运行 `worker --once`，等待退避任务到期。停止独立监控。保留已验证备份、部署版本和原配置。
2. 用当前版本检查 `status`。演练和回退都要指定同一个 `--target`。执行前会输出当前版本、目标、队列深度、恢复限制数量、缺单数以及授权和偏好的处理方式。演练在保存点内执行回退、重新升级并验证队列，然后撤销演练。主锁、运行中的 worker 或未处理的缺单都会阻止回退。
3. 下例回到 V6.3 的 `venue_58_history`，保留队列、授权记录和通知偏好，旧版忽略偏好。普通库回退到 V8.9 指定 `venue_89_feedback`，回退到 V8.7 指定 `venue_87_customer`，回退到 V8.4 或 V8.5 指定 `venue_84_mobile`，预检的 `mobile_quick` 应为 `active`。回退到 V8.3.3 指定 `venue_833_integrity`，预检的 `mobile_quick` 应为 `preserved_inactive`。V8.3.3 新增写入任期、终止指令记录及每个对账进程的心跳。回退时保留已终止指令并阻止旧程序为这些请求新增分录，重新升级后再由应用读取终止状态。V8.3 和 V8.3.1 使用 `venue_83_appeals`。V7.5.1 至 V8.1 使用 `venue_751_feed`。V7.0 至 V7.5 可回到 `venue_70_spaces`，保留消息和偏好，升级时按原始消息重建未读计数。V6.5.1 至 V6.9 使用 `venue_651_operations`，回退保留部署编号，旧程序不会检查该编号。V6.4 和 V6.5 使用 `venue_64_notifications`，保留队列和偏好功能。V5.1 使用 `venue_51`，必须先清空队列并完成恢复核验，回退会移除队列和服务监控结构、暂停受影响的策略并撤销相应许可。只在核对过演练输出且确需回退时执行第二条命令。切换到对应旧程序和依赖，避免新版同时启动造成自动升级。
4. 再次前进时先停掉旧服务，用新版本运行升级并确认版本、角色权限和行情来源。若使用 Compose，重新启动一次性 `roles` 服务后再启动 worker 和 observer。确认健康、账本、订单和登录后才开放操作。

```sh
uv run python -m fd_paper_trading.paper_exchange.ops_cli rehearse --target venue_58_history
uv run python -m fd_paper_trading.paper_exchange.ops_cli rollback --target venue_58_history --confirm-rollback
```

```sh
uv run python -m fd_paper_trading.paper_exchange.ops_cli upgrade
uv run python -m fd_paper_trading.paper_exchange.ops_cli status
```

## 恢复后的交易限制

[恢复工具](../../src/fd_paper_trading/paper_exchange/database_backup.py) 仅修改待切换库。它清空复制来的队列和心跳，撤销交易授权和密钥核验，暂停活动计划，保留未结订单、回报及资金流水。每个已知账户绑定独立记录恢复批次、还需查证的订单和资金快照版本。账户改名或轮换密钥不会改变原账户绑定。

1. 保留旧库，记录备份时点、故障时点、恢复耗时、备份后新增的流水和未结订单。在资金对账中检查模拟账本。核对原库与外部原始记录，尤其注意备份后新建的订单。切换命令通过 PostgreSQL COPY 比对两个库的本机钱包序号和外部订单编号，仅输出切换耗时、流水序号缺口、缺失订单数、无法归属到还原用户的订单数和受限账户数。账户页面单独提示该绑定缺失的订单数。逐笔核实保留库和交易所的原始记录，缺失订单不会被补发。无法归属的记录须先由运维人工处理。
2. 在“交易所账户”逐笔核对。查单失败、撤单待确认、改单待核实和未确定状态不能通过。明确的终态回报可以完成该笔查证。还原期间保留手工查单、明确撤单和紧急停止入口，暂停自动计划与自动撤单。
3. 在最后一次有效查证后重新同步账户。快照须完整、匹配、含账单且未过期，不能有未平差异。在途同步或此前的资金快照无效。确认时再次检查最新批次和快照版本。
4. 在“备份内订单”通过且资金已核对后，逐笔对照保留库和场外留档。每笔“核销缺单”需确认原始最终状态、填写留档凭据编号并通过本机密码确认。一次显示最多 20 笔，处理后继续显示剩余项。只保留请求编号、核销状态、凭据引用、批次、时间与快照版本，禁止填入密钥或凭据正文。换快照或再次恢复后，须按新版本重新核验。旧备份若只有缺失总数，先保留现场并从含原单号的库重新比对。单凭余额匹配无法解除限制。
5. 仅账户本人可勾选“我已核对”并使用本机密码确认。解除限制会留下审计记录。交易仍需按原有门槛分别核验、启用和授权。缺少外部证据时继续暂停，不要绕过核验。

“待核验的历史账户”会列出已移出配置的绑定、恢复批次、待查单和缺单数。只有恢复前已完整对账、有只读来源证明、没有交易授权或委托记录、资金冻结、仓位、历史交易事件及其他阻断证据的记录，才显示“归档只读记录”。本人核对后勾选确认并输入本机密码。系统重新检查该批次和快照版本，单独解除这一条限制并记录审计。再次绑定后仍需重新同步。

缺少只读来源证明的旧备份以及有风险记录的绑定都需要在原交易所、原站点重新绑定同一 UID，再走原核验流程。相同别名不能代替原身份。恢复核验完成前，组合继续限制新增风险。

## 演练与现场记录

```sh
uv run --locked python scripts/verify-paper-recovery.py --previous-release --adjacent-release --report exchange-drill.json
uv run --locked python scripts/check-exchange-load.py --drill exchange-drill.json --report exchange-release.json
```

需预先准备 `postgres:17.2-alpine` 和[离线发布验收指南](./release-workbench.md#运行发布验收)列出的 V5.1、V6.3、V7.3、V7.5、V7.5.2 和 V7.7 提交。两条命令均只写新报告文件。不带两个版本参数时仅演练数据库版本回退，无法通过完整发布验收。CI 从固定提交导出旧代码，运行旧版本 API、读取原账本并重新升级。V7.5.2、V7.7 与本次候选版使用相同的数据库版本，回退时保留现有结构并分别重新运行两个版本的程序。测试使用临时 PostgreSQL、随机回环端口和临时密钥。报告显式标记 `scope=offline`，不包含登录信息或具体订单。

| 测量 | 口径 |
| --- | --- |
| 峰值 | 4 个合成账户，分别实测切换前后两个 ASGI 窗口的并发均达到 48。切换前 12 笔新单、36 次重放，切换后重放 48 次，分开核对分位耗时 |
| 故障 | 分别计量两个应用实例从断锁到恢复行情、重新登录并写入全新订单的耗时，验证这笔新单重放不重复入账，旧主在途和后续请求均被拒绝。另测两个独立进程同端口接管至行情可用的用时。对账消费还覆盖事务中断与竞争 |
| 还原 | 从开始切换到原库保留、账本及授权复核结束。缺口时间从备份开始保守计至故障，缺失条数来自切换前后实测。保留原库并暂停核验，不自动回放 |
| 回退 | 记录数据库回退与旧代码冒烟用时，以及重新升级和复核的总时间。覆盖旧备份和破损归档 |

现场验收使用 [JSON 模板](./acceptance.example.json) 的私有副本。保存在仓库与静态目录之外，限制读取权限。给 API 配置 `FD_VENUE_EVIDENCE_FILE` 绝对路径、`FD_EXCHANGE_TARGET` 环境代号（1–48 位小写字母、数字、短横线或下划线，首位字母或数字）及 `FD_EXCHANGE_RELEASE` 完整小写 40 位 Git SHA。匹配版本、目标、发布提交和行情来源的 `scope=target` 记录才进入“发布验收”。可在 `/venues?tab=checks` 查看或导出脱敏 JSON。文件最多 128 KiB，由受信任的运维人员维护，系统不会独立鉴定记录真伪。

[V7.5.2 现场验收和运行手册](./site-release.md)说明持续观测、容量预算、灾备核销、真机验收、处置与审批。采样 API 和审核环境在采样前固定 `FD_EXCHANGE_PLAN_DIGEST`。真机与模拟器分批取证。最终复核绑定原始证据及处置内容，旧表格缺少控制摘要或批次信息时应重测，原有账户恢复限制继续独立生效。
