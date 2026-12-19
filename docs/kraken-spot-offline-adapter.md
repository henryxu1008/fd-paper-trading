# Kraken Spot v2 只读行情适配：离线基础

这是 **BTC/USDT 现货参考报价**的数据契约，不是永续标记价，
不会供现有模拟订单、余额、强平或对外页面使用。仓库里没有接入 WebSocket、
实际供应商请求、密钥、订阅开关或上线权限。所有测试帧均为手写合成数据。

## 对接边界

- spot_subscription_messages() 返回订阅形状，仅供验证：instrument 启动快照，
  ticker 指定 BTC/USDT、BBO 及快照。不执行订阅。
- KrakenSpotFixture 由未来的单消费者传输层驱动：连接时取一个代际号，
  回调必须保留原套接字的代际号和 UTC 接收时钟；旧代际已排队的帧不会恢复报价。
- 一代连接要看到健康 status、目标品种健康的 instrument 快照及足够新的 ticker
  快照。随后才接受时间严格递增的有效 BBO。保留 UTC 来源与接收时间，Decimal 保留价格精度，
  行情产物明示 spot，没有执行价或永续标记价字段。
- 断线、链路静默、市场受限、缺报价、损坏或交叉盘会拒绝提供新可用报价。
  心跳只维持链路，不能延长价格有效期。默认价格时限 10 秒、链路静默时限 4 秒，
  仅是本地可调测试策略，不是交易所保证；来源时钟在接收时钟之后也拒绝。
- 只读状态没有换用其他行情的回退。状态消息与接收时钟在真实网络的兼容性、
  ticker 实际时间分布、速率限制以及商业展示授权仍未验证。

官方参考：[Ticker](https://docs.kraken.com/exchange/api-reference/spot-websocket-v2/ticker)、
[Status](https://docs.kraken.com/exchange/api-reference/spot-websocket-v2/status)、
[Instrument](https://docs.kraken.com/exchange/api-reference/spot-websocket-v2/instrument)、
[Heartbeat](https://docs.kraken.com/exchange/api-reference/spot-websocket-v2/heartbeat)。
