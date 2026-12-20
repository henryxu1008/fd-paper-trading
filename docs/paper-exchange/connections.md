# V3.7 统一执行与 V3.8 交易所模拟盘

[合成行情实例](http://127.0.0.1:38981/connections) · [公开行情实例](http://127.0.0.1:39081/connections) · [路线图](./roadmap.md)

本页只支持第三方模拟资产。交易所模拟价格、可用余额、手续费和撮合结果可能与本机终端不同。真实账户有[独立入口、凭据与授权流程](./venues.md)，模拟连接不会自动升级为实盘。

除启动时临时输入外，可选用[本机系统凭据库与轮换向导](./accounts-orders.md)。启用凭据库时在向导中选择站点，不与临时账户配置混用。[统一订单](http://127.0.0.1:38981/order-center?environment=demo)保留模拟盘原单和核验记录。

| 入口 | 成交与资金来源 | 操作范围 |
| --- | --- | --- |
| 原有交易终端、跟单、机器人、策略和开发者 SDK | 本机钱包和模拟撮合 | 保留原有风控、交易纪律和订单中心 |
| 交易所模拟盘 → Binance Spot Testnet | Binance 现货测试账户 | 候选 USDT 现货交易对的限价买卖、查单与撤单 |
| 交易所模拟盘 → OKX Demo | OKX Global、US / AU 或 EEA 模拟账户 | 同上，仅现货现金模式，须有对应交易对 |

**本机限额、冷静期和练习金重置仅影响本机订单。** 关闭网页、重启应用或禁止新增委托均不会自动撤销普通模拟挂单。[OKX Demo 联调验收](./readiness.md)有独立确认步骤，授权后会尝试撤销该笔演练单。需要紧急处置时，也可直接在交易所模拟环境核对和处理。

## V4.6 与 V4.7

查看[站点、交易对与私有回报配置](./adapters.md)。默认候选交易对为 BTC/USDT 和 ETH/USDT。在模拟盘点击「测试连接」读取实际可用规格。仅更改候选列表不会修改已提交的委托。

## 选择 OKX 模拟盘站点

登录 OKX，在「交易 → 模拟交易」内点击头像，打开「模拟交易 API」，创建专用密钥。详见[欧易 API 常见问题](https://www.okx.com/zh-hans/help/api-faq)。操作前核对页面有「模拟交易」或「Demo trading」标识。选择 API trading，只勾选 Read 和 Trade，不勾选 Withdraw 或 Transfer。

| 本机启动提示 | 来源 |
| --- | --- |
| `KEY` | 创建成功后由 OKX 显示的 API Key |
| `SECRET` | 同一结果页的 Secret Key |
| `PASSPHRASE` | 申请 API 时自己设置的 Passphrase。请与本机登录密码、OKX 登录密码分开 |

若提示「Complete identity verification to access this feature」，请在 OKX 官方页面由本人完成身份验证，或暂停申请。更改本机站点不能更改账户所属地区。模拟单只使用模拟余额，遇到要求充值的提示时请先停止并核实是否处在模拟环境。

按[账户注册站点](https://www.okx.com/docs-v5/en/)选择下表中的值。服务端只使用一个固定目标，不会根据 IP、语言或接口错误自动切换。不要将密钥在不同站点间试用。

| 账户注册站点 | `-OkxDemoSite` 或 `FD_SANDBOX_OKX_SITE` | Demo REST 域名 |
| --- | --- | --- |
| [Global](https://www.okx.com/docs-v5/en/#overview-demo-trading-services) · `www.okx.com` | `global`（默认） | `openapi.okx.com` |
| [US / AU](https://app.okx.com/docs-v5/en/#overview-demo-trading-services) · `app.okx.com` | `us` | `us.okx.com` |
| [EEA](https://my.okx.com/docs-v5/en/#overview-demo-trading-services) · `my.okx.com` | `eea` | `eea.okx.com` |

仅使用本人所在地区和账户支持的服务。公开行情可读并不代表可交易。站点、币对、账户模式、权限或余额不符合时请停止。切换站点前先处理所有未结订单，查单、撤单和断线恢复都需要原站点和原密钥。旧版 OKX 模拟订单沿用 Global 绑定。

## 在 Windows 上绑定账户

1. 先按[启动指南](../../README.local-paper.md)启动实例并注册。进入账户菜单中的「交易所模拟盘」，复制所选实例中本人的账户 UUID。两个实例的账户通常不同。
2. 在 [Binance Spot Testnet](https://developers.binance.com/en/docs/products/spot/testnet/general-info) 创建测试网 HMAC 密钥，或在 [OKX 模拟盘](https://www.okx.com/docs-v5/en/#overview-demo-trading-services) 创建模拟 API 密钥和口令。仅使用所在地区可用的官方模拟环境，不使用生产密钥。连接检查需要读取模拟账户，发单和撤单需要模拟交易权限。
3. 关闭使用该实例的网页，在仓库根目录的 PowerShell 7 中运行以下命令。提示时输入 UUID 和对应模拟凭据。首轮建议只检查连接。

```powershell
$ownerId = [guid](Read-Host '本机账户 UUID')
$site = Read-Host 'OKX Demo site (global/us/eea)'
./scripts/stop-paper-exchange.ps1 -KeepDatabaseRunning
./scripts/start-paper-exchange.ps1 -OkxDemoSite $site -OkxDemoOwner $ownerId
```

4. 重新登录并点击「测试连接」。该操作执行签名的账户查询，页面不返回密钥或余额。确认成功后，如需发模拟单，可使用以下命令重新启动。每次启动都需要重新输入凭据。

```powershell
./scripts/stop-paper-exchange.ps1 -KeepDatabaseRunning
./scripts/start-paper-exchange.ps1 -OkxDemoSite $site -OkxDemoOwner $ownerId -EnableSandboxOrders
```

Binance 改用 `-BinanceTestnetOwner $ownerId`。也可同时指定两个账户，开关对本次指定的两家都生效。公开行情实例需给停止和启动命令都加上 `-PublicQuotes`。脚本在完成依赖准备后隐藏输入，只向应用进程传递凭据，不将凭据写入启动参数或本地状态文件。

也支持在服务进程环境中配置以下变量。请勿把密钥写进版本库、网页、命令历史或聊天。未绑定时仅本人能看到自己的 UUID 和配置说明。每个实例每家交易所最多绑定一个本机用户。不同用户请使用独立的模拟账户。

| 前缀 | 必填后缀 | 新委托开关 |
| --- | --- | --- |
| `FD_SANDBOX_BINANCE_` | `OWNER`、`KEY`、`SECRET` | 仅 `ENABLED=1` 启用 |
| `FD_SANDBOX_OKX_` | `OWNER`、`KEY`、`SECRET`、`PASSPHRASE` | 仅 `ENABLED=1` 启用 |

`OWNER` 使用规范小写 UUID。配置后重启进程生效。禁止新委托后仍可核对和撤单。系统按 API Key 指纹绑定已有记录，换用不同的 Key 无法查询或撤销原委托，轮换前请先核对未结委托。原凭据失效或丢失时需在交易所模拟账户中直接处理。

## 逐单核对与恢复

- 选择交易所、交易对、方向、价格与数量，检查限价和订单金额，输入当前**本机登录密码**确认。普通委托仅支持现货 GTC 限价单，价格和数量均为正的十进制数，最多 10 位整数和 8 位小数。实际精度、最低金额和余额由目标交易所校验。
- 交易所受理后点击「核对状态」，查看累计成交和交易所订单号。OKX 的受理回执不包含最终成交结果。页面显示所有未结委托和最近 30 笔终态委托。重新加载列表只读取服务端记录，逐单核对才向交易所查询。
- 申请撤单需要再次验证密码。撤单待确认时仍可能成交。核对结果可能是已成交、已撤销或仍有未成交数量。请同时对照交易所记录。
- 请求超时、应用重启或暂时查不到原单时，请保留请求编号和客户委托编号。处理中的请求最多占用 30 秒，之后用原记录核对。不要换新编号重复下单。未能确认时保留原状态，交易所测试环境清理历史也可能导致记录无法追溯。
- 若收到 HTTP 451，检查交易所在当前环境的服务可用范围。不会改用生产地址、其他交易所或本机撮合。

## 实现与验收

[执行接口](../../src/fd_paper_trading/paper_exchange/execution.py)由登录入口决定目标。第三方接口只在本机交易所启用，要求本人交互会话，拒绝开发者密钥和通用令牌。接口统一使用 `/api/v1/exchange/connections` 前缀，`venue` 只能是 `binance` 或 `okx`。

| 请求 | 行为 |
| --- | --- |
| `GET /`（前缀本身，无尾斜杠） | 查看本人绑定状态、适配器能力、配置确认编号、推送状态和委托记录 |
| `POST /{venue}/check` | 发送空 JSON 对象，检查专用模拟密钥并读取可用现货规格 |
| `POST /{venue}/orders` | 提交上次查看的对应连接 `review_id`、`request_id`、`symbol`、`side`、`price`、`quantity` 和 `current_password`。价格和数量必须是字符串 |
| `POST /{venue}/orders/{request_id}/refresh` | 发送空 JSON 对象，使用交易所订单号核对。缺少订单号时用原客户委托编号查询并核对原始委托参数 |
| `POST /{venue}/orders/{request_id}/cancel` | 提交 `current_password` 申请撤单，仅按已确认的交易所订单号执行 |
| `POST /okx/rehearsals/preview` | 可选传入候选 `symbol`，缺省使用候选列表第一项，获取[联调预检](./readiness.md)的分阶段结果，满足条件时返回短期编号 |
| `POST /okx/rehearsals/{request_id}/run` | 仅提交本机 `current_password` 与 `confirmation`，服务端按原预览发起一次演练 |
| `POST /okx/rehearsals/{request_id}/resume` | 提交 `current_password`，继续查询原单并尝试撤单，不会补发买单 |

[订单记录](../../src/fd_paper_trading/paper_exchange/connections.py)在出站前提交，释放账户锁，按用户与请求编号去重。相同请求返回已保存的记录，更换交易所或参数返回冲突。网络调用不持有钱包锁。迟到响应必须匹配操作版本、原委托号和累计成交量。

[适配器](../../src/fd_paper_trading/paper_exchange/sandbox.py)复用 [pybotters](https://github.com/pybotters/pybotters) 的签名和 aiohttp 的客户端中间件。仅在第三方请求时加载。Binance 固定为 `testnet.binance.vision`，OKX 使用[固定站点列表](../../src/fd_paper_trading/paper_exchange/venue_adapter.py)，每个请求都校验 `x-simulated-trading: 1`。签名后检查目标，禁止重定向。通用服务的实盘发单仍关闭，停止路由不会把远端订单直接标记为已撤。

| 验收层次 | 覆盖范围 |
| --- | --- |
| [离线签名测试](../../tests/test_exchange_sandbox.py) | 执行真实 SDK 签名，截获网络传输，校验请求、异常和回报解析 |
| [临时 PostgreSQL](../../tests/test_exchange_connections.py) | 账户隔离、并发防重、查询恢复、密钥轮换、撤单和成交竞态 |
| [浏览器](../../web/e2e/connections.flow.ts) | 访问未配置接口，再由测试拦截模拟账户回报，验证下单、核对和撤单 |
| 两家模拟账户分别验收 | 使用本人专用模拟凭据检查连接，提交模拟委托，核对交易所订单号、成交数量和撤单终态。记录执行环境和时间，勿记录密钥。此项不能由公开行情请求或离线测试替代 |
