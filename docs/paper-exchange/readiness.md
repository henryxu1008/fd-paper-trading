# V4.5 OKX Demo 联调与发布验收

[公开行情实例的 OKX Demo](http://127.0.0.1:39081/connections?venue=okx) · [发布验收](http://127.0.0.1:39081/venues?tab=checks) · [外部账户配置](./venues.md) · [路线图](./roadmap.md)

先在公开行情实例完成联调，后续只读核对也使用同一实例、同一本机用户。合成行情实例可以单独演练，两边的证明互不通用。先按[注册站点选择 OKX Demo](./connections.md#选择-okx-模拟盘站点)，再核对页面中显示的模拟盘域名。所有步骤均可保持实盘执行关闭。

| 检查 | 操作 | 能验证的范围 |
| --- | --- | --- |
| 公开接口 | 登录后打开「交易所模拟盘」→ OKX Demo →「运行预检」 | 无需密钥。检查服务器时钟、BTC/USDT 交易规格和买卖一档，未配置密钥时到此为止 |
| 模拟账户 | 使用本人模拟密钥启动后，再次运行预检 | 签名查询账户权限、账户模式、借币设置和可用 USDT。没有开单权限时不生成可执行预览 |
| 模拟订单 | 允许模拟订单后，预检并明确确认一笔演练 | 下单、核实挂单、申请撤单、查询撤销终态和累计成交数量 |
| 真实账户只读核验 | 「真实账户」→「发布验收」→「核验密钥权限」，再按需执行只读同步 | 逐账户核对两组密钥的 UID 和权限，再核对账务与未确认委托。核验不发单，也不启用交易 |
| 目标环境 | 在目标机器做备份还原、真机验证和停单演练 | 按[分环境验收记录](./venues.md#v44-分环境验收)留存证据。CI、公开行情和模拟盘结果不能替代真实账户回报或真机测试 |

## 不使用密钥

先按[本机指南](../../README.local-paper.md)启动，启动命令可加 `-OkxDemoSite` 指定注册站点。首次运行时只需点击「运行预检」，打开页面不会自动访问私有账户。预检使用同一站点的时钟、现货规格与行情接口，不接收用户提供的网址。模拟请求始终带 [OKX Demo 标识](https://www.okx.com/docs-v5/en/#overview-demo-trading-services)。

本应用要求时钟偏差不超过 20 秒，盘口相对交易所时间最多滞后 15 秒或超前 5 秒。若时钟异常，请校准应用服务器的系统时钟并重新预检。若接口受限，请核实官方服务可用范围。不会切换至生产交易接口或改用本机成交。

## 本人模拟账户演练

在 OKX 的模拟环境创建专用密钥，只授予读取和交易权限，禁用提现。按[账户配置说明](https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-account-configuration)核对账户模式 1 或 2，关闭现货借币和自动借币。请勿使用实盘密钥，不要把密钥贴到网页、聊天、截图、命令参数或仓库。

以下命令针对 Windows PowerShell 7 的公开行情实例。先在未配置的 OKX Demo 页面复制本机用户 UUID。停止服务前先核对其他未结委托，重启不会清空数据库或自动撤销普通挂单。若该实例正在管理外部订单，请先按[停单说明](./venues.md#v40-人工交易与停单)安排维护。

```powershell
$ownerId = [guid](Read-Host '本机账户 UUID')
$site = Read-Host 'OKX Demo site (global/us/eea)'
$env:FD_VENUE_EXECUTION = '0'
$env:LIVE_PRODUCTION_ENABLED = '0'
./scripts/stop-paper-exchange.ps1 -PublicQuotes -KeepDatabaseRunning
./scripts/start-paper-exchange.ps1 -PublicQuotes -OkxDemoSite $site -OkxDemoOwner $ownerId
```

在脚本的隐藏输入提示中提供模拟 API Key、Secret 和 Passphrase。登录后预检，确认仅提示尚未允许新增模拟委托。准备好发送一笔**可能成交的模拟买单**后，再次运行以下命令并按提示重新输入模拟凭据。

```powershell
./scripts/stop-paper-exchange.ps1 -PublicQuotes -KeepDatabaseRunning
./scripts/start-paper-exchange.ps1 -PublicQuotes -OkxDemoSite $site -OkxDemoOwner $ownerId -EnableSandboxOrders
```

1. 重新预检。服务端按买一价的 98% 向下取价格步长，数量按最小数量和约 2 模拟 USDT 的较大者向上取数量步长。名义金额超过 **10 模拟 USDT** 时阻止演练。只接受 BTC/USDT 现货现金模式的 [Post Only 买单](https://www.okx.com/docs-v5/en/#order-book-trading-trade-post-place-order)。
2. 在 60 秒内点击「核对演练委托」，确认价格、数量和金额，输入 `OKX DEMO` 与当前**本机登录密码**。服务端只接受原预览编号，禁止客户端修改方向、价格、数量或执行目标。重新预检会使旧预览失效，包括在其他标签页发起的预检。
3. 核对「最近一次演练」中的时间和成交量。须独立查到零成交挂单、收到撤单受理、再次查到同一交易所订单号已撤销且累计成交为零，才记录通过。任一阶段发生部分或完全成交，请在交易所模拟环境处理模拟资产。应用不会自动反向交易。
4. 最近一次演练记录绑定本机用户和模拟站点，有效期为 30 天。实盘适配器只支持 OKX Global，仅最近一次为 Global 且通过的演练可满足其演练条件。区域模拟盘结果会列在脱敏报告中。未完成、失败、过期或恢复自备份的记录均不放行新增风险。普通委托、取消请求本身和离线测试不会生成有效证明。

### 断网、超时与恢复

出站前持久化请求编号。一次请求只发一次买单。若页面显示尚未确认终态，请用「继续核对与撤单」处理原单。已有交易所订单号时始终按该编号查询和撤销。仅在未收到下单回执时，才按客户委托编号查找并比对交易对、方向、模式、价格、数量和创建时间。

保留原模拟凭据时，后台主进程会从发单后约 45 秒开始尝试恢复未完成的演练。首小时重试间隔至少 60 秒，之后至少 15 分钟。重启或关闭新增模拟委托后仍可继续核对和撤单。恢复逻辑没有重新下单入口。若凭据失效、交易所清理历史或持续查不到订单，须在交易所模拟环境直接排查，无法证明的记录保持待核对。

## 核验和导出

在公开行情实例按[账户绑定指南](./venues.md)配置独立的只读与交易密钥。可以保持单笔和每日限额均为零、应用实盘开关关闭。点击「核验密钥权限」后输入本机密码，服务端只执行查询，校验两组密钥是否指向预期账户、权限是否符合分工，记录审计事件。验证结果最多保留 120 秒。更换配置、重启或核验失败时必须重新核验。真实订单会单独校验权限、操作者开关、额度和用户授权。

「导出脱敏验收记录」从服务端重新读取本人各账户检查结果和最近一次演练时间，生成 `release-4.5.json`。报告省略用户、账户别名、交易所 UID、密钥指纹、余额、委托编号和成交明细。报告只反映下载时的检查状态，不能用于授权。接口位于 `/api/v1/exchange/venues` 下，分别为 `POST /{name}/check-keys` 和 `GET /release-report`，均需本人交互会话。

## 自动化覆盖

- [协议与签名](../../tests/test_exchange_sandbox.py)、[演练与异常恢复](../../tests/test_exchange_rehearsal.py)、[权限与额度](../../tests/test_exchange_venue_execution.py)使用真实 SDK、隔离 PostgreSQL 和拦截的测试回报。
- [浏览器流程](../../web/e2e/rehearsal.flow.ts)覆盖输入确认、恢复、用户界面与服务端报告隔离。常规 CI 不依赖交易所网络。
- 需要额外核对当前网络时，可在本机设置 `$env:FD_OKX_PUBLIC_PROBE='1'` 后运行 `./scripts/test-paper-exchange.ps1 -Browser`。它在临时实例中使用新注册的测试用户，仅访问 OKX 公开接口。完成后可用 `Remove-Item Env:FD_OKX_PUBLIC_PROBE` 清理该标志。
