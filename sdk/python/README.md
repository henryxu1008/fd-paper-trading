# FD Paper Python SDK

用于 FD Paper 的本机模拟交易，支持 Python 3.12 及以上版本。使用 [HTTPX](https://www.python-httpx.org/) 调用模拟盘的开发者 API。应用仅连接 `127.0.0.1`，支持合成行情端口 38981、公开行情端口 39081 和独立 Compose 端口 39181。每个端口对应独立的练习账户和凭据。客户端忽略系统代理，拒绝跟随重定向。

## 安装与只读查询

在仓库根目录，激活一个用于客户端的独立 Python 虚拟环境。执行 `python -m pip install ./sdk/python` 安装。也可以在项目已有开发环境中直接运行只读示例。

在[开放平台](http://127.0.0.1:38981/developer)创建只读密钥。在 PowerShell 7 中从隐藏输入读取密钥，避免写进命令记录。

```powershell
$env:FD_PAPER_KEY = Read-Host -MaskInput 'Practice developer key'
try {
  python sdk/python/example.py
} finally {
  Remove-Item Env:FD_PAPER_KEY
}
```

示例只读取 BTC 行情、模拟权益与第一页订单数量。要切换实例，请在运行前设置 `FD_PAPER_PORT` 并换用该实例的密钥。也可以在自己的脚本中通过参数传入密钥。

```python
from getpass import getpass

from fd_paper_sdk import PaperClient

with PaperClient(getpass("Practice developer key: ")) as client:
    snapshot = client.markets("BTCUSDT", timeframe="1m", limit=10)
    print(snapshot["time"], client.portfolio()["equity"])
    page = client.orders(symbol="BTCUSDT", status="PENDING")
    if page["items"]:
        latest = client.order(page["items"][0]["id"])
        print(latest["status"])
```

## 交易命令与重试

所有命令需 `trade` 权限，下列方法只能操作本机模拟账户。金额、价格和数量用十进制字符串，时间使用服务器的 UTC 秒时间戳。

| 方法 | 参数 |
| --- | --- |
| `place_order` | 命名参数 `request_id`、`quoted_at`、`product`、`side`、`symbol`、`quantity` 和对应产品的可选字段 |
| `cancel_order` | 订单 ID 与命名参数 `request_id` |
| `close_order` | 模拟永续合约仓位 ID 与命名参数 `request_id`、`quoted_at`，可选 `quantity` |

使用 `place_order()` 回执中的 `id` 调用 `order()` 查询委托，或调用 `cancel_order()` 撤销尚未成交的数量。普通限价单立即部分成交并继续挂单时，还会返回 `fill_id` 供查询。永续合约平仓请从 `portfolio()["active"]` 选取状态为 `ACTIVE` 的对应仓位 ID。

发送一条新指令前生成并保存 `uuid.uuid4()`，同时保存完整参数。报价时间取自 `markets()` 的 `time` 字段。客户端不会自动重试。若遇到 `httpx.RequestError`，服务端可能已成交。先核对订单记录，确需重试时保留同一个 UUID 和所有原始参数，包括报价时间。成功的重复请求会返回 `replayed=true`。非成功响应抛出 `PaperError`，通过 `status_code`、`code` 判断原因。

## Webhook

[签名验收与回调示例](../../docs/paper-exchange/webhooks.md)使用单独的 Webhook 签名密钥和 `receiver.py`。不要将开发者访问密钥交给接收器。在 `sdk/python` 目录中执行 `python -m pip install '.[receiver]'` 一并安装接收器需要的 FastAPI 和 Uvicorn。

[接口契约、限额与错误码](../../docs/paper-exchange/developer.md) · [密钥客户端实现](fd_paper_sdk/client.py)
