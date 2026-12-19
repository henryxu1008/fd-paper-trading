# 本机模拟交易

本分支基于 MIT 许可的 fd-paper-trading。Windows 本地运行版保留注册登录、虚拟资金账户、现货持仓、模拟成交和订单历史。不连接交易所，不接受真实充值，不提供实盘或测试网下单。

## 启动

安装 Git、PowerShell 7、Python Launcher、Node.js 与 Docker Desktop。确保本机有 `postgres:17.2-alpine` 镜像；启动脚本不会自动拉取镜像。第一次在项目目录执行：

```powershell
py -m uv sync --locked --python 3.12
Push-Location web
npm ci --ignore-scripts
npm run build -- --mode local-paper
Pop-Location
pwsh -NoProfile -File scripts/start-paper-local.ps1
```

打开 http://127.0.0.1:38581/；手机布局为同一站点的 `/m`。注册一个**仅用于本机演示**的账户，再创建模拟资金账户。可在搜索或观察列表打开 BTC-USD、ETH-USD。行情由本地程序生成，不代表任何市场的真实报价。

- 网站和独立 PostgreSQL 分别只绑定 `127.0.0.1:38581`、`127.0.0.1:38582`。
- 启动脚本保留本机模拟订单与账户，不改其他 Docker 应用。每次应用进程重启后重新登录，历史数据仍在专用容器中。不要删除容器或本机专用状态目录，除非确实要丢弃模拟数据。
- 这个入口不挂载实盘配置、策略或 MCP，也拒绝非模拟订单。上游通用启动命令并不是本地模拟入口。
- 进入「交易终端」查看同屏价格图、最近模拟买卖报价、模拟下单和账户摘要；手机沿用底部导航。没有真实盘口数据时不展示深度。布局参考 Apache-2.0 的 [tbt-paper-terminal](https://github.com/TheNewMikeMusic/tbt-paper-terminal/tree/a82fab28f59d889837bf96e359a23b92ffca1e3d)，未复制代码、静态资源、订单引擎或行情生成。合约、跟单、真实行情与对外发布均不在本次范围。

## 验证

启动后可重复跑下面的用例。它们只连接本机模拟器，并创建独立的测试账号。

```powershell
.venv\Scripts\python scripts/verify-paper-local.py
node web/verify-paper-local.mjs
```

覆盖注册登录、双账号隔离、普通并行模拟买单、重复提交不重复记账、现金和持仓对账、撤单、T+0 平仓、UTC 当日盈亏以及 Edge 桌面和 390px 页面。上游全量后端测试另需真实的 fd-quant 测试依赖。本地启动验收不等于可公开部署；生产之前应完成依赖审计与全套回归。
