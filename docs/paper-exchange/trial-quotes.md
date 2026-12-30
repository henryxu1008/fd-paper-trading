# 免费模拟教学站的只读实时行情

[试用站部署](./customer-trial.md) · [账户与公开注册](./trial-accounts.md)

## V9.6 的 24 小时统计

加密现货继续使用来源的滚动行情。股票、商品和外汇共用行情进程已有的历史接口，后台逐个预热 15 分钟 K 线，与图表共用请求、缓存及限流。每个品种取以 UTC 整刻钟为边界的 96 根连续已收盘 K 线。若历史服务迟发收盘数据，同一窗口在边界两分钟后至多追加一次后台补取。已有完整统计不会被同一窗口较短的图表响应覆盖。最高最低取窗口极值，涨跌按首根开盘到末根收盘计算，成交量同源累加。外汇源没有成交量，保留空值。商品与股票的量仅代表对应永续合约。报价和成交模拟仍按独立的实时标记价及原有时效门槛执行。

接口的 `statistics` 记录区间、截止秒、已收到和所需根数。启动时显示等待，缺口或周末不足一整窗时不计算。跨过下一整刻钟后允许旧结果保留最多 90 秒供读取器轮转，显示实际截止时刻，超时清空。刷新失败不得用旧缓存中的未完成 K 线充当收盘价。涨幅榜只统计开市、报价有效且有可用统计的品种。所有统计仅供展示，不回填交易账本、深度、逐笔成交或策略信号。

行情只驱动模拟订单、风控和估值。账户、余额、撮合、盈亏和手续费全部留在练习账本。不会请求交易所身份、授权、私有账户数据或代用户下单。练习资金的币种换算沿用原有教学规则。

| 页面品种 | 外部输入 | 用于练习的价格与盘口 | 允许成交的最长报价年龄 |
| --- | --- | --- | --- |
| 10 个 USDT 加密货币对 | [Binance Spot 行情专用服务](https://developers.binance.com/en/docs/products/spot/faqs/market_data_only) | 现货逐币行情、成交与盘口，K 线使用历史窗口及实时更新 | 5 秒 |
| 黄金、白银、铂金、铜、WTI、布伦特、天然气 | [Hyperliquid 公开信息接口](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) 的 xyz 永续合约 | 每 3 秒采样合约盘口，以最优买卖价中点标记 | 5 秒 |
| AAPL、AMZN、MSFT、NVDA、TSLA | 同上，对应的 xyz 股票永续合约 | 合约盘口中点，和股票交易所最后成交价可能有差异 | 5 秒 |
| EUR/USD、GBP/USD、USD/JPY、AUD/USD | [gTrade Arbitrum 公开价格流](https://docs.gains.trade/developer/trading-api/websocket) | 合约标记价和明示的模拟买卖价差及深度 | 10 秒 |

商品按表格顺序对应 `xyz:GOLD`、`xyz:SILVER`、`xyz:PLATINUM`、`xyz:COPPER`、`xyz:CL`、`xyz:BRENTOIL`、`xyz:NATGAS`。股票、商品和外汇均采用合约参考行情。合约和标的市场的计价、基差、交易时段和可成交量可能不同。K 线按来源保留原始价格口径，股票和商品为合约成交，可能偏离当前盘口中点。图表按需获取最近最多 300 根，参考合约图表缓存 30 秒。无成交量、无历史和缺口保留为空。原教学指数 XGUSD 没有外部标的，实时模式中移除，已有历史不改写。

试用站使用 `pandas-market-calendars` 判断标的市场时段。加密货币全天，股票按 NASDAQ，外汇按 FOREX，商品按 CME Globex 能源和金属教学时段。休市仍可能收到合约价，页面标注休市，练习盘不撮合。断流、时间异常、过期、异常价差或来源不匹配会阻止有关成交，保留原始观测时间和最近估值，撤单仍可用。不会替换为合成价格、Yahoo 延迟数据或其他合约。

## 网络与用途

- 沿用 `httpx`、`websockets`、FastAPI、行情解析器、录制与回放、APScheduler 和 PostgreSQL 主写入锁。每个站点共用一个无凭据的 `quote-feed`，不对宿主机发布端口，不挂载账本、密钥卷或用户资料。API 使用内部网络读取，试用站公网代理仅指向原 gateway。保留原有 SMTP 部署的出站限制。
- 行情进程仅请求固定的行情订阅、时钟、历史 K 线和公开盘口。外部域名为 `data-api.binance.vision`、`data-stream.binance.vision`、`api.hyperliquid.xyz`、`api.gains.trade`，使用 TLS 443。Hyperliquid 的 POST 固定为只读 `/info`，遵守[权重限制](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits)。被拒绝或限流后退避，不切换域名绕过限制。
- 限于免费、无广告、无引流或分成的开放教学。Binance 现货数据经筛选、格式化和采样，相关衍生展示按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 署名并同许可共享。参见 [Binance 行情条款](https://bin.bnbstatic.com/static/cms/cg08ou2ak0tn7mcplvfg/file/357e770240217327e18cb0709bffb5012253c00efaa7b52eb96add4d2fdb99c9.pdf)。只提供教学界面所需视图，禁止开放上游转发、行情订阅服务或数据集下载。各上游条款分别适用，变更用途前重新核实授权。

## 已绑定公开行情的站点升级

从 `venue_94_quotes` 升到 `venue_102_channels` 沿用原来源与工作区。正常的模拟挂单、持仓、提醒和预算计划可以保留。复制冷备后先对比账户与账本，再启动写入进程。升级不会替已有用户授权公开成交。新授权和合约跟单流水需要新版读取逻辑，不允许对试用库原地降级。复核与回退条件见 [V10.5 验收](./v105-acceptance.md)。

## 首次切换和核验

运营后台的验收清单和容量测量继续使用模拟账本身份 `local_synthetic`，并核对目标、提交和工作区。行情视图和健康接口使用 `trial_quotes`。如有现场证据，可将只读验收文件挂到 API 的绝对路径并设置 `FD_VENUE_EVIDENCE_FILE`。此配置不授予交易权限。不得把其他发布版本的验收结果用于本次发布。监控和事件处理使用 `feed_binance_spot`、`feed_hyperliquid_xyz`、`feed_gtrade_fx` 区分来源。休市期间缺少可观测品种时，不能据此核验故障恢复。

1. 用 `python scripts/verify-exchange-trial.py` 做离线隔离演练。在目标网络先独立验证行情来源，并备份和验证数据库、身份验证器和证书卷。保存旧发行包及其配置。
2. 在原有 `compose.exchange.yaml`、`compose.exchange.trial.yaml` 后叠加 `compose.exchange.trial.quotes.yaml`，保留站点专用覆盖层、项目名称及原有环境设置。核对 `docker compose config`，仅 API 增加 `FD_TRIAL_LIVE_QUOTES=1`，worker 和 observer 不读取行情。禁止同时启用 `--public-quotes`、读副本、外部账户或密钥服务。
3. 使用 `paper_exchange.trial_policy.PREFLIGHT_SQL` 对旧库做只读预检。未结委托、仓位、持币、跟单或价格提醒等有任一项时先停止发布。由账户所有者处理后再重试。不得批量平仓、撤单、删除提醒或重置余额。暂停入口，在经核验的隔离副本上启动新版并保留原卷。
4. 升级至 `venue_94_quotes` 后，主节点在取得写入锁的事务内复核并绑定行情模式。已有绑定的站点重启后须重新收到新报价才可成交。误删配置、回退到合成行情或降级会阻止启动。
5. 入口开放前核对 `/health` 的 `quotes` 为 `trial_quotes`、`/api/v1/auth/trial` 的注册模式、账户和账本一致性。用 `/api/v1/exchange/markets?symbol=BTCUSDT` 等检查来源、观测时间、开闭市、盘口和 K 线。核对 26 个品种，按来源检查调度状态的 `feeds` 计数。服务存活不代表每个市场都有最新报价。
6. 尚未放行客户写入时若验收失败，停用新副本并恢复未被改写的旧部署。重新放行后不可直接覆盖新账本。故障时保留绑定和新数据，先暂停受影响的撮合、恢复行情或前向修复。
