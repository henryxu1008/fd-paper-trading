# V8.5 现场验收和运行手册

适用于由运维人员管理的本机练习实例。合入代码、运行 CI、通过现场检查均不会启用交易所或解除账户恢复限制。交易所联调继续暂停。本次仓库验收只用合成行情、临时 PostgreSQL、浏览器与 Android 模拟器。目标环境容量、持续运行、异机恢复和真机结果等现场项目仍待核验。

## 1. 准备目标和处置记录

1. 按[离线发布验收](./release-workbench.md)先完成依赖检查、恢复和相邻版本往返。部署前保留候选版本、旧版本、校验过的备份和恢复材料，确认停单与回退负责人。V6.3 会忽略新版通知偏好。回退前先关闭设备提醒，重新升级后核对设置再打开。
2. 在静态目录和仓库之外复制[私有验收模板](./acceptance.example.json)。限制写权限并对每次修订单独留档。绑定已通过 `ops_cli status` 核对的工作区 UUID `FD_EXCHANGE_WORKSPACE_ID`、实际部署代号 `FD_EXCHANGE_TARGET`、部署代码的 40 位小写 Git SHA `FD_EXCHANGE_RELEASE` 和私有文件绝对路径 `FD_VENUE_EVIDENCE_FILE`。文件不超过 128 KiB。填写 `acceptance.target`、小写规范格式的 `workspace_id`、`release` 和实际 `source`。现场使用 `scope=target`。旧版 6.5 及更早表格、错库或过期证据须重新验收。
3. 在采样前保存空白计划 `plan.json`，沿用 `version=7.5`。填写 `plan.approved_at`（批准的 UTC 秒，早于全部实测开始）、`plan.reference`（内部预审依据）、`plan.previous_release`（实际回退版本的 40 位小写提交号）、`plan.workers`（稳定期预期的对账进程数）和 `plan.peak_seconds`（30 至 3600）。在对应检查里填写峰值 `required_concurrency`、`required_rps`、`limit_ms`，接管、回退和停机的 `limit_ms`，恢复的 `rto_limit_ms` 和 `gap_limit_seconds`。保持所有实测记录为空，最终审批为 `hold`。
4. 由负责预审的运维人员在核实计划后计算计划摘要。下例使用绝对路径 `$Evidence`，并假设已设置工作区、部署代号和构建号。将摘要作为独立部署配置 `FD_EXCHANGE_PLAN_DIGEST` 固定在采样 API 和审核环境。计划与原始记录保存在受控目录，禁止记录密钥、账户、连接串和原始订单。

```powershell
$env:FD_VENUE_EVIDENCE_FILE = Join-Path $Evidence "plan.json"
$plan = uv run --locked python -m fd_paper_trading.paper_exchange.release_check --source local_synthetic --fingerprint plan
if ($LASTEXITCODE -ne 0) { throw "请检查计划和部署配置" }
$env:FD_EXCHANGE_PLAN_DIGEST = $plan
```

容量窗口在 API 启动时绑定计划摘要。V8.5 也要求独立采样进程启动前设置同一个 `FD_EXCHANGE_PLAN_DIGEST`。24 小时观测按小时核对计划与实测样本数，默认每 5 秒共 17,281 点。旧报告缺少摘要或分窗记录需重新采集。无预审摘要仍可本地演练，无法通过现场验收。改变预算、回退版本、采样时长或部署身份须重新预审、更新配置并重启采样。旧版无计划的观测或无新控制摘要的恢复记录需要重测。摘要用于发现材料变更，实际人员身份、原件和时间真实性由独立审批流程确认。

## 2. 持续观测

在目标实例使用[独立只读监控账户](./operations-resilience.md#监控与报警)和回环练习库。通过进程环境提供 `PAPER_DATABASE_URL`，保持主机唤醒。下面的命令在仓库根目录执行，报告应写入已准备好的私有目录，示例使用 PowerShell。

```powershell
uv run --locked python -m fd_paper_trading.paper_exchange.ops_cli soak --duration-seconds 86400 --interval-seconds 5 --report "$env:TEMP/fd-soak.json"
```

API、所有对账进程和采样进程都要设置 `FD_EXCHANGE_WORKSPACE_ID`、`FD_EXCHANGE_TARGET`、`FD_EXCHANGE_RELEASE`。用部署系统提供的实际构建提交号启动 API。当选实例在持有主锁的连接上登记部署代号和构建版本。每次采样比对这两个值，并核对当前锁的持有者。报告保留匹配次数、切换次数、队列和未入队积压峰值以及最长超期时间。缺失、错连或换版都会使本次记录无法通过验收。旧观测文件若没有这些字段，应重新采集。同一部署、同一版本的主备切换单独计数。运维仍需核对镜像与部署配置，进程自报的版本不能独立证明镜像来源。

对账进程以每次启动的独立编号登记版本、角色与数据库时间。内置对账按一个进程计数，外置对账按进程数计数，同进程的并行消费通道共享一次启动身份。只读视图仅汇总 30 秒内的活跃进程，逐次核对其部署、构建和内置或外置角色，未报版本的旧进程同样会阻止通过。报告中的 `min_workers` 和 `max_workers` 都必须等于 `plan.workers`。滚动升级期间先单独观测，待旧进程停止且心跳过期后开始正式稳定性观测。旧进程重新出现、换版或进程数变化后需重新采集。超过一天的历史心跳分批清理。

首次完成采样后，每隔约一分钟在原文件刷新进度。运行中的记录为 `ended=running`，中断、文件不完整或采集器重启须从头连续观测。每次只读事务同时检查工作区编号，运行途中错库或身份变化不能通过。默认读合成行情库，公开行情库加 `--public-quotes`。仅查询本地心跳、队列、对账计数和主锁，复用现有独立监控器，不制造交易负载。运行时长按单调时钟计算，最大采样间隔也考虑壁钟跳跃。报告只写新文件，包含聚合计数和最多 64 次告警状态变化。主锁持有者变化次数只反映采样时看到的变化。对账尝试数包含失败尝试。

- 将生成的完整 JSON 对象放入 `acceptance.checks.soak.observation`，核对无误再填写该项的人工记录。观测作用域固定为 `observation`，单独的观测文件没有放行效力。
- 本版最低观测时长设为 24 小时，默认每 5 秒采样。采样间隔和实际最大间隔均不得超过 15 秒。记录须与环境、来源、版本一致，正常跑满指定时长，无告警、失败或无法解释的采样缺口。短测、提前中断和过期观测均无法通过。报告有异常采样时退出码为 2，人工中断为 130。
- 每隔 5 秒执行一次健康检查的长期监控仍用 `ops_cli observe`。配合外部存活探针和[已有 Prometheus 规则](../../docker/exchange/alerts.yml)监视采集器失联。归档现场原始时间序列。

## 3. 容量、容灾和设备

| 检查 | 取证与通过条件 |
| --- | --- |
| 峰值负载 | 在隔离的目标测试实例运行已批准的代表性负载，固定数据集、时长和并发，保留请求时间分布。填入实际并发、总请求数、错误数、整段毫秒数与 P95。并发至少 2 且达到预定值，错误为零，P95 在预算内。成功请求率按成功数乘 1000 除以总毫秒数向下取整，须达到预定每秒请求数。离线固定请求不代表目标容量。 |
| 主备接管 | 依照[接管步骤](./operations-resilience.md#启动与接管)，在隔离目标上记录旧主停止、备机取得锁并恢复服务的时点，至少两个实例、无重复执行、耗时在预算内。核对原始请求回执和入账次数，禁止重发。保留旧主在途请求拒绝且未入账的证据，`inflight_rejected` 至少为 1，`unexpected_writes` 必须为 0。在新主上以独立编号提交一笔新的模拟订单，核实 `fresh_effects` 恰好为 1。将故障至这笔新单成功的耗时填入 `duration_ms`。 |
| 备份恢复 | 按[异机演练指南](./recovery-probe.md)对比两台宿主机上独立数据库的冻结快照，保留原库。记录恢复耗时、备份开始至故障的时间缺口、缺失条数与逐条核销数。RTO 和 RPO 都须满足，冻结源库与恢复库的订单、资金和分录摘要必须一致。若有差异，需查明、核销并重测，不能靠手填已核销数通过。另核对原始订单与资金流水，未核对订单及资金差异均为零。 |
| 回退和停机 | 先冻结新指令，核对在途请求，停消费与调度，再按[版本回退步骤](./operations-resilience.md#升级与发布回退)操作。按[版本往返指南](./recovery-probe.md)保留旧版、升级、回退、再升级四份核对记录。记录旧版重新可用耗时、回退错误和停机后的意外写入数，后两项须为零。 |
| 移动设备 | 按[移动端清单](./mobile.md)分别记录真机和模拟器。真机项要求 `platform=physical`、实际重连、重复点按和通知测试均有样本，重复执行与未核对笔数都为零。模拟器项 `emulator` 单列，不能抵扣真机检查。 |

接管、订单、资金、停机和真机五项人工记录各自填写独立批次 `batch_id`、独立原始依据 `reference`、实测开始和结束 UTC 秒 `started_at`、`finished_at`，再填写记录时间 `at`、处置、测量值及 `passed`。要求 `started_at < finished_at <= at`。首次无故障时 `retest_of` 为空数组。有模拟器结果时也填这些字段。模拟器和真机不得共用批次或依据，即使只填写了部分模拟器数据。

## 4. 故障处置、复测和发布检查

发现持续告警、超预算、账务不一致或未决操作时，将 `review.disposition` 置为 `hold`，保留原证据。停止新增操作，核对主进程和数据库、处理队列及账本，必要时按[恢复手册](./operations-resilience.md)隔离、切换或回退。不要清表、重发原单或直接解除账户限制。

在 `acceptance.incidents` 逐条追加处置记录，无事件时保留空数组。以下是尚未解决的示例。

```json
{"check":"restore","at":1800000000,"reference":"case-001","disposition":"open","resolved_at":null}
```

`check` 对应检查项的键。归档原始记录后，按实际结果填写 `reconciled`、`recovered` 或 `rolled_back`，补充解决时间。受影响检查须在解决后复测，持续运行项须从解决后重新起算。对于人工检查，处置记录还要保留失败批次和原始依据，示例如下。

```json
{"check":"device","at":1800000000,"reference":"case-002","disposition":"recovered","resolved_at":1800000600,"failed_batch_id":"phone-01","failed_reference":"log-01"}
```

新批次的 `started_at` 须晚于相关故障的最后解决时间。填写新批次、新原件编号，在 `retest_of` 中列出本项全部已解决的处置编号，例如 `["case-002"]`。重复使用原批次或原件会阻止通过，修改填表时间无效。

独立复核人员完成全部核验后，填写 `review.at`、`review.reference` 和 `review.disposition=approved`，运行下列只读命令。将输出的 64 位摘要写入私有文件的 `review.evidence_digest` 字段。此摘要绑定整份验收内容（仅排除摘要字段本身），包括原始观测、人工记录、处置及复核时间和依据。任何改动都需要重新复核。审批命令只输出摘要，不会写入文件或替代人工决定。缺少有效复测或复核时保持暂停。

```powershell
$env:FD_VENUE_EVIDENCE_FILE = Join-Path $Evidence "acceptance.json"
uv run --locked python -m fd_paper_trading.paper_exchange.release_check --source local_synthetic --fingerprint review
```

保存并归档带摘要的签核原件，再执行最终检查。

```powershell
uv run --locked python -m fd_paper_trading.paper_exchange.release_check --source local_synthetic --report "$env:TEMP/fd-site-decision.json"
```

命令只读私有文件，不连接数据库或交易所。按实际部署选择 `local_synthetic` 或 `public`。输出脱敏摘要，只有全部条件满足才返回 0，未完成返回 2。报告路径须为新文件。审核原件时使用相同的部署环境变量。「管理后台 → 运行监控 → 发布验收」、连接页及导出报告复用同一套校验，显示缺失项、处置和审核状态。每项结果和审批有效期为 30 天，未来时间无效。保留每版私有依据和导出结果。即使检查全通过，仍须按运维流程单独决定何时发布。

## 5. V7.5 采集与复核

### 在 Compose 部署上观测

首次初始化时不设置工作区编号，按[工作区说明](./workspaces.md)取得该库的 UUID。后续将工作区、目标、构建三个变量固定到部署配置。API 和只读观察器共用部署代号与构建号。若需在容器中读取最终签核表，设置 `FD_SITE_DIRECTORY` 为仓库外、仅包含验收文件的私有目录，使用 [Compose 覆盖文件](../../compose.exchange.site.yaml)。仅 API 以只读方式挂载该目录，容器 UID 70 需要读取 `acceptance.json` 的权限。密钥、备份及原始快照留在其他目录。

以下命令在已核对版本、工作区和观测时段的专用环境执行。示例中 `$Evidence` 是宿主机私有取证目录。长测期间保持主机运行并避免重建观察器。短测与未完成采集均无法通过。

```powershell
$Stack = @("-f", "compose.exchange.yaml", "-f", "compose.exchange.site.yaml")
docker compose @Stack config --quiet
docker compose @Stack up -d --build --wait
docker compose @Stack exec -T observer python launch.py soak --duration-seconds 86400 --interval-seconds 5 --report /tmp/soak.json
docker compose @Stack cp observer:/tmp/soak.json "$Evidence/soak.json"
```

### 测量模拟下单容量

仅在已批准的隔离测试实例启动前设置 `FD_EXCHANGE_PEAK_SECONDS`，取 30 至 3600 秒。默认关闭。事先记录目标和预算，在「管理后台 → 运行监控」查看状态。

- 从进程接收首个 `POST /api/v1/exchange/orders` 开始，用单调时钟计时。只观察已有模拟下单流量。不会自动造单、连接交易所或生成外部负载。授权测试人员按事先批准的分布执行下单，查询、撤单、后台轮询与行情订阅不计。
- 并发为服务端实际重叠的请求数峰值。到期后不接收新样本，等待已接收的请求全部结束。总耗时包含等待时间。P95 按最近秩取对应毫秒分桶上界。超过 60 秒的样本、时钟跳变、拒绝、异常、重放均使本次采样不能通过。审批时复核压测客户端的实际响应、请求分布及网络耗时。
- 采样由当前 API 进程持有。切换或重启会丢失原窗口，须重测。每个窗口只保留固定数量的分桶和总数，独立于有限的请求链路缓存。具备 `metrics_export` 权限的管理员、审计员可在完成后导出 `capacity.json`。按 `capacity_export` 查找审计，核对文件摘要。
- 在 [V6.7 离线负载](./capacity.md)中，重放用于检验去重。现场容量仅核算首次提交，不能拿离线报告填入该项。

### 核对真机

按[原生端手册](./mobile.md)和[移动端操作清单](./device.md)分开登记真机与模拟器的型号、Android 及 WebView 版本。每项均需实测前后台切换、弱网、重连、连续点按、TalkBack 和核对原单。通知需分别验证预期送达和预期抑制，`notification_tests` 等于 `delivered` 与 `suppressed` 之和。模拟器结果不能抵扣真机。漏报、重复执行、未核对订单及失败数均须为零。投递回执只说明系统接口接受通知，实际可见性仍需现场确认。

### 生成未审批草稿

将完整观测、容量、[恢复及版本往返](./recovery-probe.md)报告分别保存为 `soak.json`、`capacity.json`、`restore.json`、`cycle.json`。也可以手工将原件放在对应检查的 `observation` 字段里。下例从第 1 节归档的计划生成私有草稿，自动带入实测数字，保留预算和所有待核验状态。

```powershell
uv run --locked python -m fd_paper_trading.paper_exchange.site_bundle --source local_synthetic --template "$Evidence/plan.json" --folder "$Evidence" --draft "$Evidence/acceptance.json"
```

命令成功仅说明草稿已生成。逐项核对测量、预算和内部依据，补齐接管、停机、订单、资金及移动端结果，并带入历史处置记录。按第 4 节独立复核、留档并执行 `release_check`。需要复测时使用解决事件之后新开始的完整采集，修改表格日期不能替代重测。

## 6. V8.5 分阶段放量验证

先完成上述九项现场检查和复核。使用预审计划、候选镜像、隔离的合成行情测试实例与练习账户。整个过程只有一个可写主进程。按预审负载的 **10%、50%、100%** 分三档施压，不按账户数或机器数折算。每档的每秒首单和并发下限按对应比例向上取整，P95 仍使用原计划上限。比例表示测试负载，命令不配置反向代理、启动发压、转移流量或执行回退。

1. 保留最初批准的私有表，设置 `FD_VENUE_EVIDENCE_FILE` 指向它。核对工作区、部署版本、数据源、计划摘要和单一写入者。想查看当前进度时运行下方第一条命令。运维后台的「发布验收 → 分阶段验证」显示同一份脱敏结果。
2. 经批准后，为该档单独准备一个目录。待上一档停止、请求排空并归档后，在隔离测试环境按[单主启动流程](./operations-resilience.md)重新启动采样 API，保留原计划的 `FD_EXCHANGE_PEAK_SECONDS`。每个进程只导出一个订单窗口，避免覆盖旧窗口。等服务和对账进程稳定后，再开始这一档观测。
3. 用第 2 节的 `ops_cli soak` 采集该档独立的 `soak.json`。观测时长至少 60 秒，建议用计划的订单窗口秒数加 60 秒，给开始、排空和收尾预留时间。待首个样本完成后再发压。观测须在上一档审批后开始，完整覆盖订单窗口和排空期，结束时刻必须晚于窗口结束。采样不得缺失、出现告警、换主、换版或进程数漂移。短观测不计入正式的 24 小时。
4. 在同一工作区导出本轮 `capacity.json`。按服务端接收时间划分三等份，逐段计数，仅容许分界处一笔偏差。总速率按含排空的总时间计算。重放、响应错误、计时异常、直方图溢出、并发或速率不足、延迟超限均须暂停。
5. 核对订单和账务后，在私有目录写 `decision.json`。只填四项，`percent` 取当前档，`at` 为实际复核 UTC 秒，`reference` 是独立批次的内部依据，`decision` 为 `confirm`、`hold` 或 `rollback`。下面的示例保留暂停状态。每次使用新的输出文件，未成功保存时继续保留原件。

```json
{"percent":10,"at":0,"reference":"replace-with-private-review-reference","decision":"hold"}
```

```powershell
$Check = "fd_paper_trading.paper_exchange.release_check"
uv run --locked python -m $Check --source local_synthetic --rollout
$Stage = Join-Path $Evidence "stage-10"
$Archive = Join-Path $Evidence "after-10.json"
uv run --locked python -m $Check --source local_synthetic --rollout --stage-folder $Stage --archive $Archive
$Decision = $LASTEXITCODE
```

| 退出码 | 处置 |
| --- | --- |
| 3 | 前置验收已通过，仍有档位待核验。检查当前档归档与下一档目标。 |
| 2 | 停止放量。核查证据、处置记录与预算。确认已写出的暂停或回退记录并保留，按第 4 节记录事件。 |
| 0 | 三档均核验通过。仍需现场负责人独立核准部署。 |

确认归档后将 `FD_VENUE_EVIDENCE_FILE` 改指新的私有文件并再次只读核验，再为下一档更换输入目录和归档名。每档绑定前一档和原审批的内容摘要。不得修改归档或移除失败记录。暂停或回退后先解决事件、重新取证并复核，再从首档开始。独立保存归档历史与操作审批，内容摘要不验证操作者身份。命令不带 `--rollout` 时沿用九项验收结果，带该参数时 `site_complete` 仅表示前置验收，`complete` 表示三档已全部完成。
