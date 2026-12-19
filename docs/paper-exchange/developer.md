# V3.4 本机模拟交易开放平台

[合成行情版](http://127.0.0.1:38981/developer) · [公开行情版](http://127.0.0.1:39081/developer) · [Python SDK](../../sdk/python/README.md) · [签名 Webhook](./webhooks.md)

本接口仅操作所选实例中的本机模拟账户。合成行情实例、公开行情实例和独立 Compose 实例使用各自的数据库和密钥。请确认端口对应自己的 FD Paper 服务，勿将端口公开到局域网或互联网。

## 创建与撤销

1. 登录目标模拟盘，打开「开放平台」。新建密钥时填写名称、权限、有效期和当前密码。建议先使用只读密钥运行 [SDK 只读示例](../../sdk/python/example.py)。
2. 收到密钥后立刻保存在自己的凭据管理器中。明文只返回一次。请勿放入 URL、代码、日志、对话或工单。若首次响应丢失，重新打开列表，按名称和密钥前缀确认，撤销遗失的密钥再新建。
3. 主动撤销需再次验证密码。变更密码、重置密码、账户全局凭据撤销、停用账户及角色变更均会同步撤销开发者密钥。已提交的模拟委托与仓位仍按原规则结算。交互退出登录仅影响当前会话。
4. 每个账户最多有 5 把有效密钥，可选 7、30 或 90 天。过期时间按本机系统时钟计算，与行情回放时间无关。密钥跨服务重启有效。

## 个人交易限制

网页、Python SDK 与其他开发者客户端共用[账户纪律设置](./discipline.md)。新增风险被阻止时返回 HTTP 409，错误码为 `discipline_orders`、`discipline_loss` 或 `discipline_cooldown`。请勿循环重试。先前已成功的请求可用原请求编号和原参数核对，撤单、卖出现货与平仓仍按正常规则处理。开发者密钥无权读写个人日志、修改限额或启动冷静期。

## 访问与权限

合成行情版基础地址为 `http://127.0.0.1:38981/api/v1/exchange/developer`。公开行情版使用 39081，默认的独立 Compose 版使用 39181。以下请求路径均相对此前缀。脚本使用单个 `Authorization: Bearer <fdp_开发者密钥>` 请求头，JSON 请求还需设置 `Content-Type: application/json`。不要把开发者密钥与浏览器会话、经典工作台令牌或 Webhook 签名密钥混用。

| 请求 | 可用权限 | 返回数据 |
| --- | --- | --- |
| `GET /markets?symbol=BTCUSDT&timeframe=1m&limit=10` | read、trade | `source`、`time`、全部品种的 `markets`、规则 `rules`，指定品种时附带 `detail`。K 线数为 1 至 300 |
| `GET /portfolio` | read、trade | 本人模拟权益、可用资金、风险、币种、持仓与活动订单，排除身份、消息、复制计划详情和账务流水 |
| `GET /orders` | read、trade | `items` 每页最多 30 单。非空 `before` 作为下一页游标。可按 `symbol`、`product`、`status`、`source`、`start` 和 `end` 过滤，时间范围左闭右开 |
| `GET /orders/{id}` | read、trade | 当前账户的一条订单及完整成交进度，数据结构与列表一致。支持模拟委托 UUID、子成交 UUID 或 `copy-序号` |
| `POST /orders` | trade | 提交模拟现货、永续合约或期权委托 |
| `POST /orders/{id}/cancel` | trade | 撤销待成交部分，正文含 `request_id` |
| `POST /orders/{id}/close` | trade | 主动平掉模拟永续仓位，正文含 `request_id` 和 `quoted_at`，可用 `quantity` 指定部分平仓量 |

`trade` 允许操作同一账户的模拟订单，包括网页提交的订单。两种权限均不能划转资金、重置练习账户、调整角色、管理密钥、控制跟单或读取管理后台。不接受客户端指定账户、执行价格或实盘模式。只读权限不发出交易指令，查看账户沿用钱包页首次初始化和每小时估值记录规则。

## 委托契约

下单需要 `request_id`、`quoted_at`、`product`、`symbol`、`side`、`quantity`。为独立的每次操作生成新的 UUID。新订单的报价时间取自最近一次成功获取的 `/markets` 响应字段 `time`，单位为 UTC 秒。服务端拒绝未来报价和超过 16 秒的报价。价格和数量使用十进制字符串。委托由本机模拟盘完成账户校验、风控、撮合、费用和记账。

| product | side | 其他参数 |
| --- | --- | --- |
| `spot` | `BUY`、`SELL` | 可用 `limit_price`、`stop_price`，高级约束见[高级订单](./advanced.md) |
| `futures` | `LONG`、`SHORT` | 需整数 `leverage`，保证金与持仓模式见[风控说明](./risk.md) |
| `options` | `CALL`、`PUT` | 需整数到期秒数 `duration`，可用 `offset_ticks`。可选时长见 `rules.premiums` |

订单命令返回 `id`、`event`、`execution` 和 `replayed`。下单回执的 `id` 是委托编号，可直接查单和撤销挂单余量。普通限价单立即部分成交并继续挂单时，回执还会以 `fill_id` 保留本次子成交编号。用子成交编号查单同样会返回整笔委托。撤单保留已成交部分，平掉模拟永续合约时请使用 `/portfolio` 中对应活动仓位的 `id`。

超时后不要换 UUID 重发。请核对订单列表，必要时只用原始请求重试。网页和开发者 API 共用同一账户的请求编号，已入账请求即使报价后来过期也会返回原回执。相同编号配不同参数会收到 409。撤销凭据后，等待执行的请求会在取得账户锁后重新检查授权，已提交的指令不能通过撤销密钥回滚。

## 速率与错误

每把密钥每秒补充 5 次调用，突发上限 15 次。开发者接口每个账户每秒补充 10 次，突发上限 30 次。交易还与网页共用每秒 5 次、突发 15 次的账户限额。令牌桶位于本机实例内存中，重启后重建。错误主体为 `{"error":{"code":"…","message":"…"}}`。

| HTTP 状态 | 处理方式 |
| --- | --- |
| 401 | 检查所选实例、密钥类型、撤销和到期状态 |
| 403 | 检查权限。只读密钥不能提交、撤销或关闭订单 |
| 404 | 检查订单 ID 是否属于当前账户 |
| 409 | 核对 `error.code`。处理重复请求冲突、过期报价、账户限额或订单状态变化 |
| 422 | 检查字段格式及多余字段 |
| 429 | 暂停发送并退避，重试保留原始请求编号和参数 |
| 503 | 调度恢复中，稍后核对状态 |

## 管理端与实现

`GET /keys`、`POST /keys`、`POST /keys/{id}/revoke` 仅限登录后的交互会话。创建和撤销还要验证当前密码。列表优先返回有效密钥，再返回最近的历史记录，总计不超过 30 条。重复提交相同创建请求会返回已有记录和 `secret: null`。若要订阅成交和结算事件，请单独配置[签名回调](./webhooks.md)。

服务端使用 [FastAPI HTTPBearer](https://fastapi.tiangolo.com/reference/security/#fastapisecurityhttpbearer) 解析授权头，复用现有账户锁、密钥摘要函数、限流、订单和钱包投影。各端共用[模拟交易命令](../../src/fd_paper_trading/api/routes/paper_exchange.py)及[成交账本](../../src/fd_paper_trading/paper_exchange/service.py)。验证见[开发者 API 回归](../../tests/test_exchange_developer.py)和 [SDK 测试](../../tests/test_exchange_sdk.py)。
