# V7.5.2 异机恢复与升级回退核对

[只读工具](../../src/fd_paper_trading/paper_exchange/recovery_probe.py)逐个钱包复用完整账本回放，并生成订单、分录、资金、风险控制、策略及日结六组摘要。比较操作只读已有快照，无需数据库连接。整个流程不发交易请求，不修改数据库，不解锁账户。仅对停写、可反复演练的模拟环境使用，交易所联调继续暂停。缺少新字段的快照需要重采。

V8.3.3 将已终止的请求号纳入控制摘要，按完整日结行生成 `days_digest`，覆盖阻断标识、原因、缺口和关联工单。独立输出日结阻断数 `blocked_days` 和未决订单数 `unresolved`。任一阶段有阻断时，即使两端摘要完全一致仍需先处理阻断再重测。核对报告的 `days_changed` 表示日结内容是否改变，不披露具体账户或缺口明细。

## 采集前准备

试用库还须单独核对[注销和留存记录](./trial-privacy.md)。钱包摘要不覆盖身份、工单或注销标记。

- 按[恢复手册](./operations-resilience.md)冻结指令并核实在途请求，保留原库和已验证备份，排空队列，停止 API、候选实例、迁移和 worker。每次采集期间均须保持停写。至少准备有钱包、订单和账本分录的样本。
- 在**宿主机**的受控环境中提供 `PAPER_DATABASE_URL`，只允许通过回环地址、显式端口连接 `paper_trading_local`。数据库角色需要读取订单和账本等相关表并调用 PostgreSQL 的 `pg_control_system()`。不要把口令或连接串写入命令行和报告。
- 提供与本机实例一致的 `FD_EXCHANGE_TARGET`、`FD_EXCHANGE_WORKSPACE_ID` 和 `FD_EXCHANGE_RELEASE`。工作区 UUID 延续源库的部署编号。构建号使用每个阶段实际运行代码的完整小写 Git SHA。始终用本次候选版的采集工具。公开行情库的采集命令需加 `--public-quotes`，仅查询本地副本。
- 现场采集必须加 `--target-drill`，并从运维资产清单注入每台宿主机固定的非零 UUID `FD_EXCHANGE_HOST_ID`。该编号与工作区编号分离，同一宿主内所有容器、虚拟环境及该机重装前后均沿用原编号。不要为单个容器或每次测试生成新编号。现场恢复要求宿主编号和 PostgreSQL 集群标识均变化。工具只保存两者各自按工作区计算的摘要。人工核对宿主资产清单、部署版本及时间同步，程序无法证明物理位置或外部提供的编号和时间真实性。
- 同机或 CI 验证时省略所有 `--target-drill`。结果固定为 `rehearsal`，即使两个独立数据库中数据完全一致，仍然不能抵扣现场验收。不同模式不能混用。
- 示例中的 `$Evidence` 指向已准备的私有目录，放在仓库和静态站点之外。报告仅写新文件，保留原件。下列文件包含部署和版本信息，不能直接对外发布。

## 异机恢复

1. 现场演练使用相同构建、相同工作区、不同宿主机和独立初始化的 PostgreSQL 集群。源机停写后先采集 `source.json`，再开始备份。
2. 按批准的备份流程记录实际备份开始时间 `$BackupMs` 和演练故障开始时间 `$FailureMs`，均为 UTC 毫秒时间戳。在另一台机器的隔离实例完成恢复并核实服务可用，继续冻结交易，再停服务采集 `restored.json`。原件与两端取证时钟须独立留档。
3. 将两份快照放入同一私有目录离线对比。下列命令顺序对应上述三个阶段，不能连续在同一台主机上执行两次采集充当现场测试。

```powershell
$Probe = "fd_paper_trading.paper_exchange.recovery_probe"
uv run --locked python -m $Probe snapshot --target-drill --report "$Evidence/source.json"

# 备份、异机恢复并核验服务后，在恢复机运行
uv run --locked python -m $Probe snapshot --target-drill --report "$Evidence/restored.json"

# 汇集两份快照后运行
uv run --locked python -m $Probe restore "$Evidence/source.json" "$Evidence/restored.json" `
  --backup-ms $BackupMs --failure-ms $FailureMs --report "$Evidence/restore.json"
```

- `rto_ms` 从演练故障时点起算，到恢复机核对完成，含本次采集耗时。`gap_seconds` 按备份开始至演练故障的间隔向上取整。前者按恢复目标判断，后者按数据缺口预算判断。
- `entry_deficit` 仅为账本总行数的净减少量。即使减少量为零，订单、分录或资金内容改变仍会失败。该流程只对冻结且完整一致的两端确认零丢失。非零缺口需逐条留档、核销和重新演练，不能由行数差自动认定已找回。
- 对照无误后把完整 `restore.json` 放进 `acceptance.checks.restore.observation`，填写实际测量值、时限、时间和依据。修改手工数字无法覆盖程序复算结果。

## 升级、回退和重新升级

在同一宿主机、同一数据库集群和工作区执行[版本切换手册](./operations-resilience.md#升级与发布回退)。启用旧版前核实兼容性。支持两个程序版本使用同一当前数据库结构，普通库也支持回到保留了部署编号的 `venue_87_customer`、`venue_84_mobile`、`venue_833_integrity`、`venue_83_appeals`、`venue_751_feed`、`venue_70_spaces` 或 `venue_651_operations` 结构。试用库只允许在同样强制邀请注册与工单分派隔离的兼容版本间切换。旧版需与候选版构建号不同，且符合事先批准的 `plan.previous_release`。每阶段验证服务可用并停止进程后，用对应实际构建号运行上述 `snapshot` 命令，分别生成下表中的文件。

| 顺序 | 实际运行版本 | 快照名 |
| --- | --- | --- |
| 1 | 原版 | `previous.json` |
| 2 | 首次升级到候选版 | `upgraded.json` |
| 3 | 原版重新可用 | `rollback.json` |
| 4 | 候选版再次可用 | `reupgraded.json` |

```powershell
uv run --locked python -m $Probe rollback "$Evidence/previous.json" "$Evidence/upgraded.json" `
  "$Evidence/rollback.json" "$Evidence/reupgraded.json" --report "$Evidence/cycle.json"
```

`duration_ms` 从首次升级快照结束至回退快照结束，包含旧版可用性核验和数据采集时间。四阶段的构建、数据库版本、先后顺序及完整摘要均需匹配。把完整 `cycle.json` 放进 `acceptance.checks.rollback.observation`，填写对应数字并按[现场验收流程](./site-release.md)复核。连续运行及压力验证应与停机演练分开排期。

## 诊断与限制

- 采集通过只读可重复读事务执行，尝试获取迁移、主进程和 worker 的事务锁。锁冲突、部署不符、缺表或权限不足会中断采集。不要依赖工具阻止绕过应用直接写库的客户端。
- 按主键排序流式读取，复用 PostgreSQL 对精确小数及 JSONB 的编码。订单包括模拟盘交易及本地保留的外部委托，分录包括钱包流水和本地保留的外部入账，资金覆盖钱包、持仓、多币余额与跟单计划。恢复流程会清空的短期委托租约不参与摘要。原始订单、账户及密钥不会写入结果。使用兼容的 PostgreSQL 版本并保留原始核验材料。
- 风控摘要覆盖账户交易纪律（日限损、次数限制和冷静期等）、组合限制与熔断状态、授权和计划游标。恢复时额外使用源库预计封存后的摘要，要求目标库实际清空授权、密钥核验状态并暂停活跃的外部计划。回退按原状比较。策略摘要覆盖发布关系、策略版本、决策及切换记录。可重建的消息计数缓存不参与核验。
- `orders_changed`、`ledger_changed`、`funds_changed`、`controls_changed`、`strategies_changed` 为 1 时相应摘要发生非预期变动。`failures` 记录单次快照中钱包回放失败数的最大值。`unresolved` 包括恢复待核验、存疑或未终结的外部委托及缺单记录。无法离线解决的事项继续暂停，禁止重发原单。
- 退出码 0 表示本次操作成功。退出码 2 表示数据不一致、输入错误或采集失败。即使对比成功，现场时限、独立人工审核和部署许可仍需分别确认。私有目录中的证据依赖运维保管和复核，摘要只能核对内容一致性。

[专项回归](../../tests/test_exchange_recovery_probe.py)覆盖同数量内容变更、主锁与错库拒绝、恢复缺口、同机误判、数据库版本往返和离线校验。
