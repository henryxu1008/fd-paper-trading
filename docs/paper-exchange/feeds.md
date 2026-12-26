# 本机行情中心

本页说明[本机交易所](../../README.local-paper.md)的报价来源和模拟成交边界。公开模式仅请求市场数据，无需交易密钥。下列阈值都是本项目的模拟规则。

## 价格与来源

在 `/api/v1/exchange/markets` 的每个品种下可查下列字段。时间均为 UTC 秒，价格使用十进制字符串。无法计算的新增价格字段返回 `null`。

| 字段 | 含义 |
| --- | --- |
| `source`、`reference`、`transport` | 标记价来源、具体参考代码、同一交易所的主备连接。 |
| `last_price` | 币对采用采样时最新的 [Binance 现货](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md)成交，聚合成交没有更新时取行情快照的最新价。股票、外汇和商品取最近一分钟参考收盘价。 |
| `mark_price`、`price` | 现有模拟估值和风险检查用价。币对取 Binance 现货行情快照，其他公开品种取已接收的参考收盘价。模拟成交通常还需消耗对应盘口。 |
| `comparison_price`、`comparison_at` | 独立读取的 [OKX 现货](https://www.okx.com/docs-v5/en/#rest-api-market-data-get-tickers)同币对最新价和源时间。正常每 10 秒请求一次全市场快照，丢弃错误币种、衍生品、倒序、未来和超过 30 秒的数据。 |
| `deviation_pct` | 两个报价都有效时按 `(OKX / 标记价 − 1) × 100` 计算。 |
| `index_price`、`index_source` | 主源可交易且两家报价偏差不超过 3% 时，显示等权平均的模拟指数，来源为 `binance_okx`。指数仅供观察，合约和期权沿用模拟标记价。 |
| `age_seconds`、`quality` | 主源行情年龄及状态。币对采用深度接收时间、行情接收时间和校时后的行情快照时间中最早的一项。其他品种按参考分钟时间计算。 |
| `observed_at`、`sample` | 行情快照的事件时间与本机发布时刻。两者都不能代替深度事件时间。 |
| `depth_received_at`、`depth_event_at`、`depth_clock` | 盘口本地接收时间、可核实的深度事件时间及其来源。页面按秒显示，原始盘口记录保留毫秒。 |

[Binance 部分深度](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md#partial-book-depth-streams)的常规消息不带事件时间。若快照本身带有合法的 `E`，记录来源 `depth20`。否则仅使用同一连接、同一交易对、最终更新号 `u` 与快照 `lastUpdateId` 完全相同的[增量深度事件](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md#diff-depth-stream)提供时间，记录来源 `depth`。事件须在校时后的接收时刻及之前四秒内。价格和数量始终来自完整的档位快照。

配对失败或旧录制缺少时间证据时，事件时间留空，界面提示收盘策略等待。普通行情展示和模拟撮合仍受原有新鲜度和质量规则约束。严格配对可能减少可执行信号，实测覆盖率需待恢复联调再验证。

币对撮合只读取已提交的 Binance 盘口。OKX 断流时，指数和偏差随参考价失效而隐藏。主源断线立即停用旧连接的盘口，即使 OKX 有报价也无法成交。币对买一或卖一与最新快照差距超过 3%、快照价格超出高低范围、有效跨源偏差超过 3% 时，暂停该品种的撮合并保留最近合格的估值。异常样本无法进入成交回放。新合格样本提交后恢复。

## 时段与状态

`session` 包含交易日历名、当前时段是否开放、当前收盘和下次开盘时间。实际下单还要看顶层 `open` 和盘口。开盘边界包含在交易时段中，收盘边界不包含。

| 市场 | 公开模式日历 |
| --- | --- |
| 加密现货 | `24/7`，要求主源行情不超过 5 秒。 |
| 美股 | `NASDAQ` 常规交易时段，含夏令时、休市日及提前收盘。 |
| 外汇 | `FOREX`，按纽约时间周日 17 时至周五 17 时连续交易。该日历不单列各国节假日。 |
| 能源和金属 | `CMEGlobex_EnergyAndMetals`，按期货代理时段安排每日休市及假日。具体合约可能另有临时调整。XGUSD 无公开参考代码。 |

公开日历来自 [pandas_market_calendars](https://pandas-market-calendars.readthedocs.io/en/latest/usage.html)，按交易所交易日标签归档。跨夜交易适用下一交易日的标签。分钟参考数据需同时满足观测时与当前时段开放、年龄不超过 180 秒，开盘前的旧样本不能在开盘后触发订单。

- `ok` 表示当前样本可用，`closed` 表示休市，`waiting` 表示等待首次报价，`unavailable` 表示没有可用来源。
- `stale` 表示报价已过期或重启后尚未确认新样本，`anomaly` 表示报价异常或来源与记录不符。公开模式暂停相关品种的撮合，仍可撤单。
- 离线盘沿用两秒采样和 UTC 工作日教学日历 `teaching_utc`，币对全天开放。最新价与标记价相同，无跨源比较和指数。

## 替换参考数据适配器

默认适配器通过 [yfinance](https://github.com/ranaroussi/yfinance) 读取股票、外汇和商品期货代理。数据可能延迟，仅供本机个人研究。参考盘口由程序模拟。

在服务装配处向 `RecordedTape(reference_provider=...)` 注入 `public_data.ReferenceProvider` 实现即可替换分钟参考源。适配器声明稳定的 `source` 标识和品种到参考代码的 `tickers` 映射。同步 `fetch()` 在工作线程中运行，返回以本机品种为键的 pandas 数据表，使用带时区、严格递增的分钟索引及 `Open/High/Low/Close/Volume` 列。接入仅支持已登记的非加密参考品种。

同一数据库已有记录的品种会核对来源和参考代码。切换来源请使用独立模拟库，避免既有订单跨源触发。历史归档提供者单独标识，替换实时适配器不会自动替换历史来源。
