# V2.8 本机备份与恢复

备份包含所选实例的完整 PostgreSQL 数据库，包括用户、账务、未完成委托、自动计划和客服工单。请只使用自己在可信本机生成的归档。网页上的 JSON、CSV 仅用于复核，不能恢复数据库。网页、浏览器缓存、宿主密钥和程序文件均不在归档内。

## 先创建备份并验证

在 Windows 上使用原 Windows 用户、PowerShell 7.2 以上版本和本机 Docker Desktop。先用 V2.8 启动一次所选实例，确保数据库已完成升级。本节示例使用合成行情实例。要操作公开行情实例，请给每一条启动、停止、备份及恢复命令都加上 `-PublicQuotes`。

```powershell
$archive = Join-Path $env:LOCALAPPDATA ("practice-" + (Get-Date -Format yyyyMMdd-HHmmss) + ".fdbackup")
pwsh -NoProfile -File scripts/backup-paper-exchange.ps1 -Backup $archive
pwsh -NoProfile -File scripts/restore-paper-exchange.ps1 -Backup $archive
```

- 可在线备份。脚本校验本机容器、标签、回环端口和实例标记，通过 PostgreSQL [pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html) 取得自定义格式的一致性快照，再用已有的 `cryptography.fernet` 认证加密。拒绝覆盖同名文件。加密前压缩包上限为 128 MiB，处理时需要额外内存。请在归档完成后立即演练。
- 省略备份命令的 `-Backup` 会写入实例目录的 `Backups` 子目录。实例目录分别是 `%LOCALAPPDATA%\PaperTradingExchange` 和 `%LOCALAPPDATA%\PaperTradingPublic`。各自的 `backup-key.xml` 和 `totp-key.xml` 由 Windows 用户保护。请妥善保留原机用户配置及密钥。丢失备份密钥将无法解密，已启用验证器时还需原验证器密钥。此流程只支持同机同用户恢复。
- 默认恢复命令仅在临时 PostgreSQL 17.2 容器内运行 [pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html)，使用临时内存文件系统、随机回环端口和一次性密码。检查归档、行情源、已启用的验证器和每个钱包的流水、余额、持仓与挂单，输出汇总数量，随后关闭临时容器。无须停止当前实例。不要在不可信的 Docker 环境中操作。

## 确认需要回到快照时再切换

**切换会使快照之后的操作从当前实例消失。** 原数据库会保留在同一容器。建议先额外备份当前实例。密码、角色、验证器绑定和运行中的自动计划都会回到快照时的状态。请先确认能使用当时的登录方式和验证器，并核查敏感权限变化。重新启动后挂单和计划可能继续执行。

```powershell
pwsh -NoProfile -File scripts/stop-paper-exchange.ps1 -KeepDatabaseRunning
pwsh -NoProfile -File scripts/restore-paper-exchange.ps1 -Backup $archive -Apply
pwsh -NoProfile -File scripts/start-paper-exchange.ps1
```

1. 关闭其他数据库客户端。明确指定 `-Apply` 并确认后，脚本先重新演练，再要求应用离线且目标库没有其他连接。
2. 在目标容器新建独立数据库并恢复。只在新库撤销 API 令牌、开发者密钥与 [Webhook 订阅](./webhooks.md)，清理会话、密码恢复码、未完成的验证器绑定和一次性备用码，避免让已撤销或用过的凭据重新生效。保留已启用的验证器。快照含有效订阅时，恢复演练会检查原实例的 `totp-key.xml` 能否解密签名密钥，不会发出回调。切换后请重新创建所需密钥与订阅。
3. 通过同一事务内的两次 [ALTER DATABASE](https://www.postgresql.org/docs/17/sql-alterdatabase.html) 切换名称。请记录命令打印的 `paper_previous_…` 原库名称。脚本不会删除原库或强行断开连接。若操作中断，请先检查库名及磁盘占用，确认现状后再决定是否重试。
4. 重新登录，检查角色、自动计划和未完成订单，在[资金对账](./accounting.md)执行完整复核，按需重新生成恢复码。如需回到切换前状态，用事先另存的当前实例备份重复上述流程。
5. 使用外部账户时，按[还原后的交易限制](./operations-resilience.md#恢复后的交易限制)查证未结订单和备份之后发生的变动。查单后重新同步，在账户页核对资金与账单，最后由本人确认。还原和核验不会自动恢复交易或自动计划。

[隔离演练脚本](../../scripts/verify-paper-recovery.py)仅生成临时测试实例。它覆盖正常恢复、错误密钥、不同实例、归档截断、错误余额、旧凭据失效以及原库保留。生产环境的异机灾备、密钥托管和定时轮换不在本机模拟盘范围内。
