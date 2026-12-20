# V4.6 交易所适配与 V4.7 私有回报

[交易所模拟盘](./connections.md) · [外部账户](./venues.md) · [OKX Demo 演练](./readiness.md) · [路线图](./roadmap.md)

**默认不订阅私有回报，实盘执行默认关闭。** 下表描述适配器能识别的服务。账户所在地区、权限、品种、余额和可用交易模式以交易所实际返回为准。当前版本离线验收不使用交易所账户。

## 服务端选择站点

| 注册服务 | 站点值 | REST 主机 | 模拟私有推送 | 生产私有推送 |
| --- | --- | --- | --- | --- |
| [OKX Global](https://www.okx.com/docs-v5/en/#overview-production-trading-services) | `global` | openapi.okx.com | wspap.okx.com | ws.okx.com |
| [OKX US / AU](https://app.okx.com/docs-v5/en/#overview-production-trading-services) | `us` | us.okx.com | wsuspap.okx.com | wsus.okx.com |
| [OKX EEA](https://my.okx.com/docs-v5/en/#overview-production-trading-services) | `eea` | eea.okx.com | wseeapap.okx.com | wseea.okx.com |
| [Binance Spot](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-api.md) | `global` | api.binance.com，测试网为 testnet.binance.vision | [ws-api.testnet.binance.vision](https://github.com/binance/binance-spot-api-docs/blob/master/testnet/web-socket-api.md) | ws-api.binance.com |

[站点与产品定义](../../src/fd_paper_trading/paper_exchange/venue_adapter.py)和[固定请求路径](../../src/fd_paper_trading/paper_exchange/venue_http.py)由服务端持有。模拟密钥和实盘读写密钥分开，OKX 模拟 REST 必须携带 `x-simulated-trading: 1`，实盘请求禁止该标识。网络失败、区域受限或站点配置错误均不会改用另一域名。切换站点前先核对所有未结订单。

## 交易对与能力

- 模拟盘分别使用服务启动环境中的 `FD_SANDBOX_OKX_SYMBOLS` 和 `FD_SANDBOX_BINANCE_SYMBOLS`，例如 `BTCUSDT,ETHUSDT,SOLUSDT`。私有推送开关为同一前缀的 `STREAM`，仅值 `1` 开启。交易授权仍由 `ENABLED` 控制。
- 外部账户沿用[服务端配置文件](./venues.md)。每个账户可独立设置 `site`、`spot_symbols` 字符串数组和 `private_stream` 布尔值。省略时使用 `global`、`["BTCUSDT","ETHUSDT"]` 和 `false`。以下仅为配置结构示例，凭据从服务环境读取。

```json
[
  {
    "id": "desk",
    "owner": "00000000-0000-4000-a000-000000000001",
    "venue": "okx",
    "site": "us",
    "uid": "123456789",
    "read_env": "FD_DESK_READER",
    "spot_symbols": ["BTCUSDT", "ETHUSDT"],
    "private_stream": false
  }
]
```

候选列表限制为 1 到 6 个不同的 USDT 现货交易对，基础币代码为 2 到 8 位大写字母或数字。选择范围受现有 USDT 估值、预算和数据库字段限制。OKX Global 永续和自动信号仍限原有 BTC、ETH 范围。区域站只开放现货适配。未覆盖的非零仓位会使同步不完整。

模拟盘点击「测试连接」后展示可用交易对和规格。普通限价单在发送前再次核对产品状态、报价步长、数量步长、最小数量及适用的最小名义金额。OKX 演练按选中的交易对生成限时只挂单预览，更改选择后需重新预检。外部账户同步时读取现货规格、账户模式与可用合约。新增风险前重新读取规格，条款变化后重新同步并确认。撤单和原订单查询保留原始标的。调整列表前请先核对未结订单和历史缺口。

从外部账户的候选列表移除交易对后，系统立即停止接受该交易对的新委托。已导入的挂单、部分成交和状态不明的订单仍按原账户、原站点补查订单及成交历史。缺少终态时继续标记为待核对，全部确认后停止补查该交易对。

## 实时回报和断流

1. 主节点按显式配置启动每个账户的独立订阅。外部账户要求公开行情实例，连接前校验只读权限和 UID。模拟盘只订阅本应用需要的订单变化。撤销配置、冻结用户、密钥轮换、服务退出或丢失调度锁会终止原订阅。配置和账户状态每 5 秒复查。
2. 复用 [pybotters](https://github.com/pybotters/pybotters) 的 REST、WebSocket 签名和 aiohttp 连接管理。OKX 订阅现货订单、适用的永续订单及外部账户的余额仓位变化。Binance 使用[签名订阅](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/ws-api/user-data-stream)，校验订阅编号并处理[订单和余额事件](https://github.com/binance/binance-spot-api-docs/blob/master/user-data-stream.md)。
3. 订阅确认后，先按原订单编号查单。外部账户还从持久化游标重叠补查订单、成交、费用、余额和持仓。收到余额、仓位或订单变化时，立即暂停新增风险，核对成功后再放行。推送仅触发核对，账本以查回的记录为准。重复消息合并，收到部分成交或终态后核对累计成交量，缺少对应历史时保留原游标。模拟盘仅更新本应用提交的委托。
4. 同一订阅的核对间隔至少 2 秒，安静时约每 45 秒再核对。中断后退避重试。启用订阅的外部账户只有在已连接、补查完成并且对账一致后才允许新增风险。最近一次核对超过 90 秒会显示延迟，仍可按原权限撤单和只减仓。停用推送需更改配置，重新授权执行。
5. 页面约每 3 秒刷新本机状态，显示上次核对、推送和重连情况。断流时先看「发布验收」及运营监控的「私有推送」（指标名 `private_streams`），再检查站点、权限、网络和历史缺口。尚未确认的委托请保留原编号。推送恢复不会补发新订单。关闭网页不停止已授权的后台任务。

## 验收范围

离线覆盖固定站点、模拟标识、签名、订阅确认、重复和迟到回报、断线补查、权限变化、主节点退出、订单幂等、桌面和手机界面。任何回放或测试数据均不能生成真实账户验收记录。各站点的实际可用币对、网络延迟、账户权限和真实回报仍需单独现场验证。
