# V3.0 本机模拟盘的 Docker Compose 部署

[Compose 配置](../../compose.exchange.yaml) · [专用镜像](../../Dockerfile.exchange) · [原本机启动器](./runtime.md)

在项目根目录运行下面的命令。需要本机 Linux 容器、Docker Compose V2 或更新版、BuildKit 和可用的包仓库。Windows 可用 Docker Desktop 的 Linux 容器模式。已有 Windows 脚本启动的两套实例可以继续运行，容器版使用独立数据库、密钥和端口。

```sh
docker compose -f compose.exchange.yaml up --build --detach --wait
docker compose -f compose.exchange.yaml ps
```

打开 [本机现货终端](http://127.0.0.1:39181/trade/BTCUSDT) 并注册练习账户。[健康检查](http://127.0.0.1:39181/health) 应返回 `mode=local_paper`、`exchange=true` 和 `quotes=local_synthetic`。首次构建会下载依赖。前端用 npm 锁文件构建 `web/dist-exchange`，后端用 uv 锁文件安装 `paper-exchange` 组。

## 网络和进程

- 网关、API、数据库、worker 和 observer 按 [Compose 的服务网络模式](https://docs.docker.com/reference/compose-file/services/#network_mode)共享网络空间。HAProxy 透传 HTTP 与 WebSocket，宿主机只发布 `127.0.0.1:39181`。API 继续使用 `local_paper` 启动器监听内部 `127.0.0.1:8081`，PostgreSQL 只监听内部 `127.0.0.1:5432`。
- 每个项目只运行一个可写 API。不要横向复制可写 API、接入其他容器、发布数据库端口或把网关映射到公网。这套配置沿用本机模拟交易的信任边界。
- 服务均以普通用户运行，根文件系统只读，移除 Linux capabilities。进程通过临时目录及各自的命名卷写入必要数据。构建使用[专用文件白名单](../../Dockerfile.exchange.dockerignore)，不复制宿主机的环境配置、备份与密钥。
- 数据库首次启动时创建独立 `venue` 用户，仅拥有该项目的练习库，不授予超级用户、建库和创建角色的权限。API 以只读方式挂载数据库登录文件。验证器密钥由启动脚本首次生成，复用现有 POSIX 文件检查。若已有验证器表而密钥丢失，启动会停止，请恢复原密钥卷。
- 一次性 `roles` 任务在 API 升级完成后经本机 Unix 套接字配置两个受限角色。该容器没有网络。只有它和数据库挂载套接字卷。`worker` 仅能读取对账所需业务表并写入报表、消费记录及 worker 心跳。`observer` 只读行情来源和汇总视图。两者均不挂载 API 登录文件或验证器密钥。
- 在 API 停止或对账服务失效期间，用 `docker compose -f compose.exchange.yaml logs observer` 查看独立告警。指标位于共享网络空间的 `127.0.0.1:9124/metrics`。监控检查、失败恢复和迁移边界见[运行架构](./operations-resilience.md)。

## V7.7 可选同源读副本

默认启动仍然只有主进程对外提供 API。仅在合成行情模式下，叠加[副本配置](../../compose.exchange.replicas.yaml)即可让同一个前端通过 [HAProxy](../../docker/exchange/haproxy-replicas.cfg) 使用两个读副本。示例使用独立项目和端口。

```powershell
$env:EXCHANGE_QUOTE_SOURCE = 'synthetic'
$env:EXCHANGE_HTTP_PORT = '39182'
$Readers = @('-p', 'fd-practice-readers', '-f', 'compose.exchange.yaml', '-f', 'compose.exchange.replicas.yaml')
docker compose @Readers config --quiet
docker compose @Readers up --build --detach --wait
docker compose @Readers ps
```

打开[合成行情终端](http://127.0.0.1:39182/trade/BTCUSDT)。首次登录由主进程的 `GET /api/v1/exchange/portfolio` 初始化钱包。主进程保留对账服务配置，在容器内另起两个[只读 API 进程](./replica-sync.md)，监听回环端口 8082 和 8083。宿主机只发布网关端口。停止用 `docker compose @Readers down`，保留卷。

- 只有 `GET /api/v1/exchange/commands/{UUID}` 和 `/api/v1/exchange/stream` 的 WebSocket 升级请求会轮询健康副本。回执响应头 `X-FD-Read-Route` 显示 `reader-a`、`reader-b` 或 `writer`。页面、登录、账户初始化、下单、撤单和其他请求始终交给主进程 8081。
- 网关每秒检查各副本的 `/health`，要求 HTTP 200 且响应含 `read_replica`。连续两次失败后摘除，两次成功后恢复。两个副本都不可用时，新读请求回主进程。已建立的推送连接需要重连。外部 `/health` 只反映主进程状态。
- 网关关闭重试。提交后断线时，用原 `request_id` 查询回执。单写主进程和 PostgreSQL 仍是共享依赖，这套配置不支持主库故障切换。

## 可选的公开行情实例

公开行情仍为本地模拟。请另选一个 Compose 项目名和端口，避免混用账本。下面是 PowerShell 示例。对这套实例的后续操作也要使用同一个项目名，启动或重建时保留这两个环境变量。

```powershell
$env:EXCHANGE_QUOTE_SOURCE = 'public'
$env:EXCHANGE_HTTP_PORT = '39281'
docker compose -p fd-practice-public -f compose.exchange.yaml up --build --detach --wait
```

打开 [公开行情模拟盘](http://127.0.0.1:39281/markets)，健康检查中的 `quotes` 应为 `public`。要回到默认合成实例，请打开新的终端，或将 `EXCHANGE_QUOTE_SOURCE`、`EXCHANGE_HTTP_PORT` 分别设回 `synthetic`、`39181`。系统会拒绝把已初始化的数据库用于另一行情源。

每个项目还需要一个可用的 Docker 网络。若出现 `all predefined address pools have been fully subnetted`，请先确认本机的地址池和已有网络。只需轮流使用两个实例时，可以对自己当前的项目运行普通 `down` 释放它的网络，再启动另一套。不要清理其他项目的网络。

## 运维与状态保留

```sh
docker compose -f compose.exchange.yaml logs --tail 100 api db gateway
docker compose -f compose.exchange.yaml down
docker compose -f compose.exchange.yaml up --detach --wait
```

普通 `down` 保留命名卷。升级代码后重新执行带 `--build` 的启动命令。API 重启会让原会话失效，重新登录后可查看原委托与[账务](./accounting.md)。若需对本实例的已注册账户执行管理员授权，使用原管理员工具并替换示例邮箱。

```sh
docker compose -f compose.exchange.yaml exec api python launch.py admin --grant --email operator@example.invalid
```

请一并保留 `database`、`login`、`keys`、`worker-login` 和 `observer-login` 这些数据与凭据卷。不要对需要保留的实例使用删除卷的选项。卷内含账号资料、登录凭据和验证器密钥，应限制本机 Docker 的访问权限。卷只能提供重启持久性。[V2.8 Windows 备份脚本](./recovery.md)绑定原来的 Windows 实例，无法直接备份或恢复这套 Compose 项目。

## 隔离验证

```sh
python3 scripts/verify-exchange-containers.py
python3 scripts/verify-exchange-containers.py --replicas
```

[验证脚本](../../scripts/verify-exchange-containers.py)只使用 Python 标准库和本机 Docker。它为每轮分配随机 Compose 项目名、本机端口和临时卷，检查网页、行情推送、权限、登录及冻结金额。验证独立对账消费、进程停止告警和恢复，再重建全部容器并验证原会话失效、账户重新登录、密钥文件保留、同一笔委托重试不会重复扣款以及两次对账快照一致。完成后移除该次生成的项目、临时卷和项目镜像。

`--replicas` 先用[临时上游](../../scripts/probe-exchange-gateway.py)演练网关分流、错误角色、租约失效、全部回主和恢复，并检查丢失下单响应时网关只转发一次。随后启动完整合成实例，在重建前后验证两个读进程都能返回同一笔已提交回执、私有推送的账户与序号一致、旧会话无法读取回执。
