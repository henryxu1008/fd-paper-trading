# 本机交易所运行配置

普通模式保持单主进程。使用同机候选进程、独立对账消费、告警和迁移工具时请参阅[V5.4 运行架构与 V5.5 恢复验收](./operations-resilience.md)。

Windows 继续使用 [PowerShell 启动脚本](../../scripts/start-paper-exchange.ps1)。脚本管理两个实例的独立 PostgreSQL、前端构建、端口和 [DPAPI 加密凭据](./authenticator.md)。Windows 启动时请勿设置 `PAPER_TOTP_KEY_FILE`。

Linux 和 macOS 可在项目目录内直接使用 Python 入口。进程仅监听 `127.0.0.1`，没有对外监听选项。运行前需要安装项目依赖、准备独立的本机 PostgreSQL，并构建前端。

```sh
uv sync --locked --group paper-exchange --python 3.12
(cd web && npm ci --ignore-scripts && npm run build:exchange)
```

## 参数

| 配置 | 作用 |
| --- | --- |
| `PAPER_DATABASE_URL` | 必填。使用 `postgresql+asyncpg`、回环主机、明确的数据库端口和库名 `paper_trading_local`。不接受查询参数。 |
| `PAPER_PORT` 或 `--port` | HTTP 服务端口，范围 1 至 65535。Python 入口保留原默认值 38581，命令行参数优先。 |
| `PAPER_WEB_DIST` 或 `--web-dist` | 已构建前端目录，必须包含 `index.html`。命令行参数优先。相对路径按启动目录解析。默认使用项目内的 `web/dist-exchange`，经典模式使用 `web/dist`。 |
| `--exchange` | 启用多市场模拟交易所。不传时启动经典练习入口。 |
| `--public-quotes` | 配合 `--exchange` 使用公开只读报价。需另配数据库、端口和密钥。 |
| `PAPER_TOTP_KEY` 或 `PAPER_TOTP_KEY_FILE` | 交易所验证器的持久化密钥，两种来源只选其一。启动器不会自动生成或替换密钥。 |

通过服务管理器或当前终端注入 `PAPER_DATABASE_URL`。连接格式示例为 `postgresql+asyncpg://USER:PASSWORD@127.0.0.1:38982/paper_trading_local`。不要把密码和密钥提交到仓库。前端目录会作为静态文件提供给浏览器，只放可公开读取的构建产物。

## 首次设置 POSIX 验证器密钥

已有验证器绑定时请恢复原密钥。以下命令仅供首次启用使用，在当前用户的私有目录显式创建新文件，已有同名文件时会退出。示例使用 [Fernet.generate_key](https://cryptography.io/en/latest/fernet/)。

```sh
export PAPER_TOTP_KEY_FILE="$HOME/.local/share/fd-paper/local/totp.key"
.venv/bin/python - <<'PY'
import os
from pathlib import Path
from cryptography.fernet import Fernet

path = Path(os.environ["PAPER_TOTP_KEY_FILE"])
path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "wb") as stream:
    stream.write(Fernet.generate_key())
PY
```

文件应由运行服务的用户持有，权限为 `0400` 或 `0600`，存放单个 Fernet 密钥，可有一个结尾换行。启动器拒绝符号链接、硬链接、非常规文件以及前端目录内的密钥文件。文件缺失、权限不当或格式无效时，显式配置的文件会阻止启动。修复文件后重试。

密钥文件本身含敏感数据。请与数据库分开保护并备份，迁移后按原密钥恢复。若未配置任何密钥，服务仍可运行，无法新增验证器或使用动态码，已启用验证器的账户仍需有效备用码。登录会话签名密钥每次启动单独轮换，重启后需要重新登录。

## 启动与检查

在同一终端启动本机模拟行情实例。

```sh
export PAPER_WEB_DIST="$PWD/web/dist-exchange"
export PAPER_PORT=38981
.venv/bin/python -m fd_paper_trading.local_paper --exchange
```

在另一终端运行 `curl -fsS http://127.0.0.1:38981/health`，检查返回的 `mode` 为 `local_paper`、`exchange` 为 `true`、`quotes` 为 `local_synthetic`。公开行情使用独立实例，另行配置好数据库和密钥后追加 `--public-quotes --port 39081`，预期 `quotes` 为 `public`。
