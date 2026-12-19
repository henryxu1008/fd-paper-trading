# FD Paper 本机模拟交易

在 Windows 上运行一个本地练习站。注册后首次打开钱包会自动记入 **10,000 模拟 USDT**。默认使用本地模拟行情。也可启动独立的公开行情实例，所有订单只在本机模拟成交，练习金无现金价值。请使用专用测试邮箱和密码。

[首页](http://127.0.0.1:38981/) · [全部行情](http://127.0.0.1:38981/markets) · [BTC 现货](http://127.0.0.1:38981/trade/BTCUSDT) · [永续合约](http://127.0.0.1:38981/futures/BTCUSDT) · [期权](http://127.0.0.1:38981/options/BTCUSDT) · [模拟跟单](http://127.0.0.1:38981/copy-trading) · [我的钱包](http://127.0.0.1:38981/wallet) · [消息中心](http://127.0.0.1:38981/messages) · [安装应用](http://127.0.0.1:38981/#app) · [页面验收](./design-qa.md)

![FD Paper 市场首页](./docs/paper-exchange/home-desktop.jpg)

## 启动和停止

安装 PowerShell 7.2 或更高版本、Python 3.12 与 uv、Node.js 20.19 或更高版本及 npm、Docker Desktop。打开 Docker Desktop，使用 Linux 容器。在项目目录执行下面的命令。若已安装 uv 并且已有数据库镜像，可直接运行最后一行。

```powershell
py -m pip install uv
docker pull postgres:17.2-alpine
pwsh -NoProfile -File scripts/start-paper-exchange.ps1
```

第一次启动会按 `uv.lock` 和 `web/package-lock.json` 准备依赖并构建网页，需要访问包仓库。脚本只在本机寻找指定的 PostgreSQL 镜像。日常启动复用本地环境和产物。前端源码更新时会重新构建，使用 `-Rebuild` 可主动同步 Python 环境并重建页面。启动脚本不会替换已运行的后端进程。后端代码或依赖变化后先停止再启动。

```powershell
pwsh -NoProfile -File scripts/stop-paper-exchange.ps1
pwsh -NoProfile -File scripts/start-paper-exchange.ps1 -Rebuild
```

- 服务启动后打开 [127.0.0.1:38981](http://127.0.0.1:38981/)。[健康检查](http://127.0.0.1:38981/health) 应返回 `status=ok`、`mode=local_paper`、`exchange=true`。
- 如需查看控制台日志，在停止后用 `-Foreground` 启动。停止脚本接受 `-WhatIf` 预览或 `-KeepDatabaseRunning` 只停应用。停止不会删除容器或清空数据。
- 数据库使用容器 `paper-trading-exchange-pg`，只绑定 `127.0.0.1:38982`。系统为当前 Windows 用户保存数据库凭据和后台日志，目录是 `%LOCALAPPDATA%\PaperTradingExchange`。请保留数据库容器和凭据文件。重启后需重新登录，历史数据仍在。
- 发现名称、端口或凭据冲突时脚本会中止。先检查 Docker Desktop 和 `app.stderr.log`。请勿用删除容器、删除凭据或重置卷的办法排错。
- 服务只监听本机回环地址。手机布局可以缩窄浏览器窗口检查。外部手机无法直接访问此地址。项目没有打包 APK、iOS 安装描述文件、在线客服或真实资金入口。

## V1.1 公开行情与回放

```powershell
pwsh -NoProfile -File scripts/start-paper-exchange.ps1 -PublicQuotes
# 停止公开行情实例，保留数据库
pwsh -NoProfile -File scripts/stop-paper-exchange.ps1 -PublicQuotes
```

[公开行情终端](http://127.0.0.1:39081/futures/BTCUSDT) 使用独立的登录、模拟余额和数据库。健康检查 `/health` 中的 `quotes` 为 `public`。应用只监听 39081，容器 `paper-trading-public-pg` 使用 39082，凭据和日志位于 `%LOCALAPPDATA%\PaperTradingPublic`。原来 38981 的练习账户保留本地模拟行情。两套数据库在首次启动时记录来源，拒绝混用，防止切换价格序列导致误成交。旧版升级会补充开仓及冻结时的原始数量和保证金。

| 来源 | 使用范围 |
| --- | --- |
| 本地模拟 | 可离线使用，27 个标的每 2 秒产生一笔模拟成交。非加密货币按 UTC 工作日更新，周末冻结，允许减仓及撤单。 |
| [Binance 公共现货行情](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md) | 10 个加密交易对共用一条只读连接，订阅 24 小时行情、深度、聚合成交和 K 线。REST 获取服务器时间及图表历史，每秒最多发布一次盘口快照。合约与期权也使用现货标的作为练习参考。 |
| [yfinance](https://github.com/ranaroussi/yfinance) | 仅供本机个人研究，受来源使用条款和可用性限制。5 个股票、4 个外汇和 7 个商品使用可能延迟的分钟线，商品使用页面标出的期货代理代码。盘口按参考价模拟，没有真实逐笔成交。XGUSD 没有对应来源，公开模式禁用。 |

公开模式需能访问外部数据源，无需用户提供交易密钥。币对盘口在本地超过 5 秒未更新、其他参考报价超过 180 秒或非工作日时暂停相关撮合，仍可撤单。行情中断时只保留最近估值，不用模拟报价补齐。恢复后按首个可用样本处理已到期或已触发的委托，无法推断中断期间的价格路径。受采样和数据延迟影响，真实市场短暂触价可能无法观测。

- 浏览器通过 `/api/v1/exchange/stream` 订阅行情。登录令牌放在首条订阅消息中，每次推送前校验账户身份。断开时自动重连并退回 HTTP 轮询。
- 图表中的「行情回放」可以拖动或播放标记价及买一卖一。只读接口 `GET /api/v1/exchange/replay?symbol=BTCUSDT&limit=300` 支持可选的 UTC 秒级截止时间 `until`。公开模式从近 15 分钟窗口内取最多 300 个有效样本，额外保留未处理的挂单历史。回放不改变当前交易时钟，也不将历史价格用于新订单。

## 三分钟体验

1. 在首页切换简体中文、繁體中文、English 或日本語，注册本机账户。进入钱包，确认流水中只有一笔初始练习金。
2. 在「行情」切换大宗商品、加密货币、股票或外汇。搜索支持名称和交易对，方向键选择、回车进入、Esc 关闭。星标自选与语言保存在当前浏览器。
3. 在 BTC 现货页输入数量 `0.01`，查看预估费用。尝试低于卖一价的限价买单，未成交时可在「当前委托」撤单。点击盘口价格能直接填入限价。
4. 切换至合约，按保证金或数量输入，查看预计强平价。可选「止盈止损」填写保护条件。成交后在「合约持仓」追加保证金、修改保护或选择 50% 部分平仓。也可选择一分钟的模拟欧式期权观察到期结算。
5. 打开「我的钱包 → 资金流水」，点击事件查看订单编号、成交价、各笔手续费、净损益及可用余额。点击「更多 → 模拟跟单」查看回测排名，选择「关注」收藏交易员，或用单独的预算启用「自动跟单」。
6. 窄屏下由交易页顶部标签切换下单、图表、盘口和市场。期权页只提供交易、图表和市场。图表支持切换周期、分时、均线、布林带、MACD、KDJ、RSI、缩放和全屏。

![登录后的现货交易终端](./docs/paper-exchange/terminal-desktop.jpg)

## V1.2 模拟交易规则

| 范围 | 本机规则 |
| --- | --- |
| 行情 | K 线周期为 1m、5m、15m、1h、4h、1d。最多展示 12 档深度和 30 条成交。数据源和标的范围见上表。 |
| 撮合 | 按买卖方向逐档撮合并记录成交明细。市价余量取消，限价余量继续挂单。单个钱包不能重复使用同一快照中已消耗的深度。各钱包独立练习，未模拟跨用户排队。预估值根据展示盘口计算，最终以流水为准。 |
| 钱包 | 一个用户共用一份模拟资金。1 USDT 固定折合 1 USD 或 150 JPY。数量精度 6 位小数，现金精度 8 位。新买入和开仓的最小名义委托额为 1 USDT。每个用户最多保留 100 个活动挂单和仓位。 |
| 现货 | 支持按数量或买入金额下单。挂单冻结对应的买入资金及手续费，或锁定可卖数量，撤单释放。单边手续费 0.1%。持有现货时可单独提交保护卖单。 |
| 永续 | 逐笔逐仓多空，10 档杠杆从 1× 到 100×。开平各收 0.04%，维持保证金率 0.5%。限价开仓预留保证金和手续费，分次成交各自建仓。允许追加保证金和部分平仓，按数量分摊保证金及费用，按剩余持仓计算风险。 |
| 条件与保护 | 买入突破卖一、卖出跌破买一触发市价或限价委托。触发后不反复解锁。若跳价超出预留金额且余额不足则撤单。止盈、止损、移动止损按标记价择先触发，自动退出未成交部分等待后续深度。触发价不保证成交价。 |
| 资金费 | 新合约按 UTC 00、08、16 时的有效行情，以名义价值的 0.01% 计入逐仓保证金，多付空收。模拟费率固定，不追补休市或断流期间缺失的多期费用。旧版已开仓位不补收。 |
| 期权 | 仅买入看涨或看跌，平值或向虚值方向偏移 1–100 个最小价格单位。到期为 1、5、15、60 分钟，对应练习费率为 0.05%、0.1%、0.2%、0.4%。每单位权利金至少一个价格跳动。到期按当时标的价格与行权价的正向差额乘数量结算。无提前行权和转售。 |
| 数据恢复 | 后台任务处理触价、强平及到期。重启后根据记录的处理时间回放首个触发点。行情时间戳超过 16 秒时拒绝下单和平仓，仍允许撤单。网络中断后可用原请求编号核实结果，重复请求不会重复扣款。 |

## V1.3 自动跟单

在[模拟跟单](http://127.0.0.1:38981/copy-trading)里，已有的「关注」只保留收藏。启用自动跟单需要单独确认，可以在[我的跟单](http://127.0.0.1:38981/copy-trading?tab=mine)查看计划、暂停、恢复、结束和查流水。

- 6 个内置交易员运行现货多头模板。排行与跟单共用当前实例行情和模板回测结果。排行按最近 21 天、126 根已完成的 4 小时 K 线计算，按收盘价记账并计现货费。公开行情等待连续且已确认收盘的数据，缺数据时不会换用模拟行情。
- 每个交易员最多一份活动计划。启用时从交易可用余额中划出至少 10 模拟 USDT，现金和持仓与手动交易隔离。按比例模式将示例买入量乘以预算除以 10,000，固定金额模式限制每笔买入的含费支出，最低可设为 1 模拟 USDT。默认从下一次成交信号开始，勾选同步已有持仓后会按当前盘口尝试买入一次。
- 本机服务运行期间，关掉浏览器也能跟单。每根已收盘 K 线只处理一次，定投示例按 UTC 每日调度。新买入使用当前盘口，示例清仓后卖出跟单持仓。手动交易和跟单共用该钱包可用深度，手续费、价差、深度和预算会使结果与排行不同。
- 暂停后停止跟随新信号，原仓位保留，计划止盈和止损继续生效。保护阈值按计划权益相对初始预算的百分比计算，后台用当前有效报价检查。恢复不追补暂停时的买单。服务停止或断流期间不会按过往价格补成交，不保证按阈值成交。
- 手动结束或触发保护时停止买入。报价不可用或深度不足时保留退出状态，等待新盘口继续卖出。清仓后一次性将剩余模拟 USDT 返还交易账户。历史计划可从「资金流水 → 自动跟单」查看。

## V1.4 资产管理

[我的钱包](http://127.0.0.1:38981/wallet)中的资金账户和交易账户都只使用模拟资金。模拟充值进入资金账户，划转到交易账户后才能用于下单或跟单。模拟提现只扣减资金账户，不收集支付信息、地址或私钥。

- 兑换支持 13 种法币、USDC 和 USDT 的固定教学汇率，以及 10 个加密货币与 USDT 的现货模拟兑换。现货兑换复用逐档撮合、手续费和手动持仓，可能部分成交。单次最低等值 10 USDT，小额余款可全部换回 USDT。
- 总权益汇总交易可用、挂单冻结、现货市值、合约权益、期权内在价值、资金账户、其他货币折算值和跟单权益，不预扣未来平仓费。累计净损益等于总权益减去 10,000 初始练习金和本轮累计净充值。划转不计盈亏。损益曲线展示本轮最近 30 天每个 UTC 小时首次读取钱包时的记录，没有观测的时段不补点。
- 点击流水事件查看成交明细。可按类别、交易对筛选，或从计划进入该交易员的流水。CSV 与界面使用同一组筛选条件，导出全部匹配记录。时间 `time` 使用 Unix 秒，`amount` 和 `balance` 对应交易可用变动和余额，`funding_change` 和 `copy_change` 分别记录资金账户和跟单成交的变动。单笔已实现损益记在 `realized_pnl`，计划结算汇总单列为 `plan_pnl`，两者不能相加。
- 重置前需撤单、清仓、结束跟单、将其他货币换回 USDT。输入 `RESET` 确认后恢复 10,000 交易练习金，资金账户和本轮净充值归零，保留历史流水和收藏。确认期间若账本发生变化，需重新核对。

## V1.5 移动端与安装

从[首页安装区](http://127.0.0.1:38981/#app)或账户中心打开「安装 FD Paper」。浏览器提供安装提示时可直接安装，也可以按页面中的 Chrome、Edge 或 Safari 指引操作。已安装后仍需启动本机模拟服务。安装入口只在模拟交易构建中启用。

- 手机版底部导航提供首页、行情、交易、消息和钱包入口。顶栏和账户中心可切换简体中文、繁體中文、英语和日语，偏好保存在当前浏览器。搜索支持不同语言的品种名。
- [vite-plugin-pwa](https://github.com/vite-pwa/vite-plugin-pwa) 通过 Workbox 生成服务工作线程。只预缓存重连页、应用清单和图标。交易页面和私有 API 不加入离线缓存，不离线排队下单。断开后重新打开页面会提示检查连接，恢复后请先核对未确认的操作。
- 页面使用本机回环地址。用 Android 真机验证时，可用数据线连接自己的调试设备，按 [Chrome 端口转发说明](https://developer.chrome.com/docs/devtools/remote-debugging/local-server)将设备的 38981 端口转到电脑的 `127.0.0.1:38981`。也可使用已授权设备上的 [ADB 反向转发](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/main/docs/user/adb.1.md)，下方命令只映射应用端口。请勿映射数据库端口。
- 在手机打开 `http://127.0.0.1:38981/`，检查安装、语言、键盘输入、横竖屏切换和消息中心。公开行情实例将两端端口换成 39081。使用完毕后移除映射。iPhone 需要设备能访问的受信任站点，本机默认配置不提供公网或局域网入口。

```powershell
adb reverse --no-rebind tcp:38981 tcp:38981
# 验证结束后移除本次创建的映射
adb reverse --remove tcp:38981
```

## V1.6 消息中心与预警

登录后，点击顶栏铃铛或手机底部「消息」进入[消息中心](http://127.0.0.1:38981/messages)。可按类型筛选、只看未读、翻页、标记单条或全部已读。全部已读只处理本次页面已知的最新消息及之前的记录，后续消息保持未读。消息按本机实例和账户隔离，阅读不改变余额或资金流水。

| 类型 | 发送条件 |
| --- | --- |
| 成交 | 现货买卖、合约开平仓和部分成交、买入期权、跟单买卖等有实际成交时记录，可按交易对打开流水。挂单冻结和重复提交不会产生重复成交提醒。 |
| 到价 | 点击交易对旁的铃铛图标，为任意可交易品种设置涨至或跌至目标价。每个账户最多同时监测 30 条，可删除。标记价首次达到或越过目标后发送一次并移除提醒，不触发交易。 |
| 风险 | 每个逐仓持仓在有效报价下首次观察到标记价与强平价的距离不超过标记价的 2% 时提醒一次。实际强平会单独通知。行情跳空或中断时可能直接强平。 |
| 期权 | 60 秒合约在最后 15 秒提醒，其他期限在最后 60 秒提醒。到期结算后另发消息。离线错过预告时段不补发过期预告。 |

消息由本机服务产生，关闭浏览器后仍会保存。打开页面时通过账户推送更新未读数，连接中断时按原有逻辑轮询。没有接入系统推送、短信或邮件。服务重启后，模拟行情能重放首次触价，公开行情只检查已持久化的有效报价，无法推测断流期间的价格。消息从升级后的新事件开始记录。

## 代码与运行边界

- `scripts/start-paper-exchange.ps1` 最终调用 `scripts/start-paper-local.ps1 -Exchange` 和 `python -m fd_paper_trading.local_paper --port 38981 --exchange`。只有显式本机模拟模式和指定的回环 PostgreSQL 数据库能挂载 `/api/v1/exchange`。本机入口不挂载实盘配置、自定义策略执行接口或 MCP。
- [模拟行情与交易](./src/fd_paper_trading/paper_exchange/)复用仓库的模拟撮合、平均成本、逐仓计算和模板回测。NumPy 生成可重放的逐笔序列。钱包事务使用 PostgreSQL 行锁，同一账户的请求编号有唯一约束。本机表按运行模式单独注册，通用 Alembic 元数据不含练习表。
- [页面入口](./web/src/exchange/main.tsx)通过 `paper-exchange` 模式单独构建到 `web/dist-exchange`。使用 React、TanStack Query、Zustand、TradingView Lightweight Charts、technicalindicators、decimal.js、Tabler Icons、cryptocurrency-icons 及 react-circular-progressbar。[许可证与声明](./web/public/third-party/)随构建提供。站内品牌和插图为 FD Paper 专用。
- [经典工作台](http://127.0.0.1:38981/classic/)沿用同一登录身份，保留原来的独立账户、BTC 场景和黄金练习数据。手动改价和自动撮合各用自己的账本，两边不转账。如果要使用原 `38581` 实例的数据，按照下一节启动原实例。
- 交互参考 [GATAS](https://gatasexchange.com/)。不接入外部账户或下单接口。费率、时段、生成行情、跟单和结算均是本项目练习规则，不代表参考站内部规则。本机版本未做公网部署验收。

## 原本机练习入口

原入口使用 `127.0.0.1:38581`、独立数据库端口 `38582`、容器 `paper-trading-local-pg` 和 `%LOCALAPPDATA%\PaperTradingMvp`。两套实例可以共存。准备同一项目的 Python、npm 依赖和 PostgreSQL 镜像后执行以下命令。

```powershell
Push-Location web
npm run build -- --mode local-paper
Pop-Location
pwsh -NoProfile -File scripts/start-paper-local.ps1
```

在 [原本机站点](http://127.0.0.1:38581/) 中注册并创建独立模拟资金账户。原版手机入口为 `/m`。原版交易终端的布局参考 [tbt-paper-terminal](https://github.com/TheNewMikeMusic/tbt-paper-terminal/tree/a82fab28f59d889837bf96e359a23b92ffca1e3d)。保留的 `scripts/verify-paper-local.py` 和 `web/verify-paper-local.mjs` 面向此原版入口。

## 开发验证

网页和本机服务的日常运行无需启动 fd-quant。仓库共享 pytest 夹具要求真实的 [fd-quant](https://github.com/FindDataTechnology/fd-quant) 测试依赖。将它检出在同级目录并准备 `.[server]` 环境，或将 `FD_QUANT_REPO` 指向已有检出目录。

合约一致性检查会逐字节比对两份源码。Windows 上如需新检出上游，使用 `git clone -c core.autocrlf=false https://github.com/FindDataTechnology/fd-quant.git ..\fd-quant` 保留 LF 换行。本仓库的 `.gitattributes` 已固定镜像文本的换行格式。不要为消除换行差异更新合约指纹。

如果从旧分支直接切换过来，Git 可能保留原本的 CRLF 文件。用 `git ls-files --eol src/fd_paper_trading/_vendor` 检查。发现 `i/lf w/crlf` 时，可在目标版本上运行 `git worktree add --detach ..\fd-paper-clean HEAD`，在新目录执行安装和测试，保留原工作目录中的改动。

```powershell
$env:FD_QUANT_REPO = (Resolve-Path ..\fd-quant).Path
$env:FD_QUANT_ROOT = $env:FD_QUANT_REPO
Push-Location $env:FD_QUANT_REPO
py -m uv venv .venv --python 3.12
py -m uv pip install --python .venv\Scripts\python.exe -e ".[server]"
Pop-Location

.\.venv\Scripts\python.exe scripts/check_contract_drift.py --check
.\.venv\Scripts\python.exe scripts/check_contract_drift.py --selfcheck
pwsh -NoProfile -File scripts/test-paper-exchange.ps1
# 安装 Chromium 后可在相同的一次性数据库中追加桌面和手机浏览器验收
Push-Location web
npx playwright install chromium
Pop-Location
pwsh -NoProfile -File scripts/test-paper-exchange.ps1 -Browser
Push-Location web
npm run lint
npm test
npm run build:exchange
Pop-Location
```

可选的 WebKit 触屏回归使用 Playwright 的 iPhone 13 设备参数。先在 `web` 目录执行 `npx playwright install webkit`，然后在项目目录设置 `$env:FD_EXCHANGE_WEBKIT = '1'`，再运行带 `-Browser` 的专项脚本。安装清单和离线重连使用 Chromium 检查，原生安装提示使用测试事件模拟。真机安装需要在目标设备确认。

专项脚本使用回环随机端口和一次性 PostgreSQL 容器，结束时停止测试容器。测试覆盖并发、幂等、账户隔离、成本分摊、触价回放、强平、期权结算、跟单重复信号与断流分批退出、兑换、划转、流水导出、重置、到价回放、风险提示、已读隔离和新旧数据库模式隔离。重启测试会在发出任何账户请求前直接检查到期时刻和入账次数，避免读取钱包时的自动撮合掩盖后台故障。不要将 `FD_EXCHANGE_TEST_URL` 指向保存用户练习记录的数据库。完整 Linux 回归配置见 [CI](./.github/workflows/ci.yml)。
