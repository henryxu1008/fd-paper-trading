# V3.4 本机模拟盘 Webhook

[开放平台 API](./developer.md) · [接收器示例](../../sdk/python/receiver.py) · [备份与恢复](./recovery.md)

每个练习账户可授权一个本机接收器，按本人的账本顺序接收订阅后新增的事件。只有浏览器交互会话可管理订阅，创建和撤销都要验证当前密码。签名密钥仅首次创建时显示，独立于开发者 API 密钥。请只在可信设备上启用。

## 运行接收器

| 入口 | FD_PAPER_PORT | 固定回调地址 |
| --- | --- | --- |
| [合成模拟盘](http://127.0.0.1:38981/developer) | 38981 | `http://127.0.0.1:39481/webhook` |
| [公开行情模拟盘](http://127.0.0.1:39081/developer) | 39081 | `http://127.0.0.1:39482/webhook` |

1. 登录目标模拟盘，在开放平台的 Webhook 区域确认固定地址，验证密码并创建订阅。记录一次性显示的 `whsec_` 密钥。遗失后请撤销重建。
2. 在已完成本机依赖安装的项目目录运行以下 PowerShell 示例。提示时粘贴签名密钥，避免把密钥写入命令历史。替换端口即可选择另一套模拟盘。
3. 在同一账户中手工执行一次模拟操作。检查开放平台上的最近事件、HTTP 状态与投递次数，或打开接收器的本机 SQLite 收件箱检查事件。示例只接收消息，不会自动下单。

```powershell
$env:FD_PAPER_PORT = "38981"
$env:FD_PAPER_INBOX = Join-Path $env:LOCALAPPDATA "fd-paper-inbox-$env:FD_PAPER_PORT.sqlite3"
$env:FD_PAPER_WEBHOOK_SECRET = Read-Host "Webhook signing secret" -MaskInput
try {
    .\.venv\Scripts\python.exe sdk/python/receiver.py
} finally {
    Remove-Item Env:FD_PAPER_WEBHOOK_SECRET -ErrorAction SilentlyContinue
}
```

收件箱属于私有数据，请存放在个人可控目录。示例同一端口同时服务一个签名密钥。切换账户时请先停止旧接收器，使用新密钥并另选收件箱。容器版的 `127.0.0.1` 属于 [Compose 内部网络空间](./containers.md)，无法直连宿主机上的接收器。不要将回调端口映射到公网。

## 协议与验签

使用 [Standard Webhooks Python 实现](https://pypi.org/project/standardwebhooks/)。回调地址由服务端按实例决定。禁止任意主机、端口、路径、查询参数、重定向与代理。

1. 发送端先向固定地址发送 `OPTIONS`，携带随机 `webhook-challenge`。接收端使用 `Receiver(secret).challenge(token)` 计算证明，返回 HTTP 204 和 `webhook-challenge-response`。握手失败时不会发送事件编号或账本内容。
2. 验证证明后，发送端再次核对订阅及账户状态，随后发送 `POST`。头部包括 `webhook-id`、`webhook-timestamp`（当前 UTC 秒）和 `webhook-signature`。接收端将未经解析的原始请求字节和请求头传给 `Receiver(secret).verify(body, headers)`，在验签、时间检查及事件编号校验通过后再处理。发送与接收设备的系统时钟需要准确。
3. 将 `webhook-id` 作为持久化唯一键，与入库操作放在同一事务。成功写入或已存在时返回 2xx。不要使用签名或发送时间去重，重投会更新签名时间。若需后续处理，应在本地事务提交后独立执行。

### 账本事件示例

```json
{
  "id": "6126c6f1-5e09-4d06-81fe-dc61425a9bc9.42",
  "type": "ledger.entry",
  "source": "local_synthetic",
  "data": {
    "sequence": 42,
    "kind": "BUY",
    "occurred_at": 1797840082,
    "trade_id": "0aa356f6-8b3c-4eca-bc2c-cf6008d907a9",
    "symbol": "BTCUSDT",
    "product": "spot",
    "side": "BUY"
  }
}
```

事件编号由订阅 UUID 和账户流水序号组成。每笔账务事件对应一条通知，可能有多笔成交对应同一订单，不能按订单号去重。`occurred_at` 是原始事件的 UTC 秒，可能早于入账和投递时间。非订单事件的交易字段可为空。回调只含列出的字段，不附带邮箱、账户编号、余额、金额或完整下单参数。需要更多信息时使用具备相应权限的只读接口查询。

## 投递、重启与撤销

- 创建时锁定钱包并记录最新已提交序号。调度器每两秒扫描一次，每批最多并行处理四个账户，每账户按顺序处理一个事件。交易提交不等待网络。握手和投递期间不持有数据库连接或账户锁。
- 网络超时、握手未通过或 POST 未返回 2xx 时，分别在 2、10、60、300 秒后重试。总计五次仍失败则累计失败事件数并继续下一条。调度、负载和应用停机可能使实际等待时间更长。耗尽重试的事件请结合订单与流水核对。
- 游标、重试次数及下次尝试时间保存在数据库中。进程中断后，尚未确认的事件可在 30 秒租约到期后重新投递。接收器已处理、发送端尚未记录成功时可能出现重复投递。
- 切换角色、修改密码、停用账号或执行全量凭据撤销时，同步撤销订阅。已经发送的请求无法撤回。重新订阅不会回放中断期间的旧事件。
- Windows 启动器和容器使用已有本机保护密钥，通过 Fernet 对签名密钥加密并绑定用户与订阅。缺少本机密钥时禁止创建，不会用新密钥替换原密钥。恢复演练验证密钥可读性，备份激活时撤销旧订阅和开发者密钥。

## 管理接口

前缀为 `/api/v1/exchange/developer/webhooks`。仅允许有效交互会话。响应禁止缓存。

| 请求 | 用途 |
| --- | --- |
| `GET` | 查看 `enabled`、`endpoint` 与当前 `webhook`，未订阅时为 null |
| `POST` | 传入 `request_id`（新 UUID）、`password` 和与 `endpoint` 完全一致的 `url`，成功返回 201、订阅信息与一次性 `secret`。重复编号或已有订阅返回 409 |
| `POST /{id}/revoke` | 传入 `password`。仅可撤销本人订阅，重复撤销不会影响新订阅 |

`delivered` 与 `failed` 分别是成功与耗尽重试的事件数。`attempts` 为当前事件已失败次数，完成后归零。`last_event_id`、`last_event_at`、`last_status` 对应最近尝试的编号、时间与 POST 响应码，握手失败或无响应时状态为空。`next_attempt` 为最早再次尝试的时间。所有时间均为 UTC 秒。
