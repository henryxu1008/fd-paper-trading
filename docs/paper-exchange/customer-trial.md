# 客户试用部署与账户操作

试用账户的数据导出、永久注销、工单清理、日志和恢复边界见[数据与隐私](./trial-privacy.md)。

客户试用使用独立模拟盘和练习资金。离线演练默认使用合成行情，免费教学站可单独启用[只读公开行情](./trial-quotes.md)。交易所账户联调继续暂停，试用环境不接受交易所密钥、外部账户连接、真实委托或出入金。正式发信、异机恢复和客户现场验证需单独验收。

## 先跑离线验收

需要本机 Linux 容器、BuildKit、Python 3.10+ 和 Docker Compose 2.24.4+（使用 [Compose 配置合并](https://docs.docker.com/reference/compose-file/merge/)）。首次构建需要获取镜像和锁定的 npm、uv 依赖。请在仓库根目录运行。

```sh
python scripts/verify-exchange-trial.py
```

脚本生成独立的 `fd-check-…` 项目、新卷和随机回环 HTTPS 端口。运行时只向本地 [Mailpit](https://mailpit.axllent.org/docs/configuration/runtime-options/) 投递演练邮件，测试程序从内部回环读取验证码。不会导入系统根证书、启动云端配置或发送外部邮件。退出时仅清理本次项目的容器、卷、网络和项目镜像。若 Docker 默认地址池用尽，可先核实一个与本机、VPN、其他 Docker 网络均不冲突的私有网段，再追加 `--subnet 10.239.87.0/27` 之类的参数，脚本会把指定网段分配给两个临时网络。

验收逐步核对以下行为。

1. 渲染两套配置，验证只有入口发布端口。离线项目启用 Mailpit，云端项目需要 SMTP 密钥文件并排除演练邮箱。
2. 校验本次生成的 CA、主机名和 TLS 证书，获取首页、健康状态和试用标志。检查经典 API、开发者和外部连接路径不可访问。
3. 空库首邀，指定邮箱注册后验证仍为普通用户。单独授权管理员，再邀请第二个邮箱，核验缺码、错码、登录与权限隔离。
4. 通过 WSS 接收用户自己的账户推送，提交一笔合成行情限价单。核验登录、练习金和首单的进度与批次统计。
5. 另外邀请客服账户，通过已有权限系统授权。提交一条[新手反馈](./trial-experience.md)，核查未分配时的访问限制、批次过滤、分派、首响、解决、回访、评分与重复提交，再重置客户密码并验证旧凭据失效。
6. 停止并重新创建全部容器，复核 CA、账户、角色、进度、已关闭的工单及订单回执，确认重启前的登录态已失效。最后停用客户并检查访问被拒绝。

## 本机部署边界

[试用配置](../../compose.exchange.trial.yaml) 叠加在[原有容器版](./containers.md)上，默认项目为 `fd-customer-rehearsal`。以下命令用于需要保留卷的本机排查，示例使用 POSIX shell。

```sh
rehearsal() {
  docker compose -p fd-customer-rehearsal -f compose.exchange.yaml -f compose.exchange.trial.yaml "$@"
}
rehearsal config --quiet
rehearsal up --build --detach --wait
rehearsal ps
ca=$(mktemp)
rehearsal exec -T edge cat /data/caddy/pki/authorities/local/root.crt > "$ca"
curl --fail --cacert "$ca" https://localhost:39443/health
curl --fail --cacert "$ca" https://localhost:39443/api/v1/auth/trial
rehearsal down
```

只发布 `127.0.0.1:39443`，可用 `FD_TRIAL_HTTPS_PORT` 换端口。使用 `localhost` 验证站点名称。Caddy 通过 [反向代理](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)把 HTTPS 和 WSS 送入 HAProxy。内部 API、数据库、指标与 Mailpit 保持回环监听，后端网络禁止外连。Mailpit 邮件随容器销毁，不向试用者开放收件箱。仅在本地验证时读取演练 CA 的公钥证书，保留私钥在 `edge-data` 卷内。

每个试用项目使用独立的数据库、登录、验证器和证书卷。API、worker 和 observer 均启用 `FD_TRIAL_ENABLED=1`，保持模拟账本身份 `EXCHANGE_QUOTE_SOURCE=synthetic`。公开行情由 API 主节点独立绑定。不可复用个人盘数据库、拼接读副本配置、共享凭据卷或只对部分服务切换账本模式。原有个人盘继续使用 `compose.exchange.yaml`。

## 专用域名部署，待现场执行

仅在已获授权的独立主机上叠加[域名配置](../../compose.exchange.trial.cloud.yaml)。先准备受控域名、DNS 解析、端口访问策略、SMTP 服务与备份。采用 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https) 申请和续签证书，80、443/TCP 只绑定指定主机地址。保留签发验证所需的访问路径，限制后台和发信服务访问范围。应用网络到外部只放行受信任的 SMTP 中继，入口网络按 DNS、证书签发和续期需要放行。

用部署系统注入以下配置。示例中的占位值不能直接用于投递。所有配置文件和凭据放在仓库及构建上下文以外。

| 变量 | 含义 |
| --- | --- |
| `FD_TRIAL_DOMAIN` | 单个完整域名，如 `trial.example.com`。仅主机名，无协议、端口、路径或通配符 |
| `FD_TRIAL_BIND_IP` | 该主机专用 IPv4 地址 |
| `FD_TRIAL_LIMIT` | 设为 `unlimited` 不限注册总人数。数字模式为 1–500，默认 30。数字模式下，管理员和已注册账户占用名额，有效待注册邀请预留名额 |
| `FD_TRIAL_PUBLIC_SIGNUP` | 默认 `0` 仅邀请。设为 `1` 后允许在试用站用邮箱和密码直接注册，无需发送邮件。见[公开注册](./trial-accounts.md#v93-公开注册) |
| `FD_TRIAL_SMTP_MODE` | `starttls` 或 `tls`，按中继服务要求选择 |
| `FD_TRIAL_SMTP_HOST`、`FD_TRIAL_SMTP_PORT` | 与证书匹配的中继主机名和端口 |
| `FD_TRIAL_SMTP_USER`、`FD_TRIAL_FROM` | 发信账号及已获授权的发件邮箱 |
| `FD_TRIAL_SMTP_PASSWORD_FILE` | 宿主机上仅供服务读取的密码文件绝对路径。Compose 挂载至 `/run/secrets/trial_smtp_password`，确保容器 UID 70 可读，其他用户不可读 |

```sh
customer() {
  docker compose -p fd-customer-trial -f compose.exchange.yaml \
    -f compose.exchange.trial.yaml -f compose.exchange.trial.cloud.yaml "$@"
}
customer config --quiet
customer config --services
customer up --build --detach --wait
customer ps
curl --fail "https://$FD_TRIAL_DOMAIN/health"
curl --fail "https://$FD_TRIAL_DOMAIN/api/v1/auth/trial"
```

确认服务清单不含 `mailpit`，只发布 Caddy 的 80 和 443。检查证书链、HTTP 跳转、`mode=local_paper`、`exchange=true`、`quotes=local_synthetic` 和 `enabled=true`。单独确认 worker 与 observer 正常、客户网络可访问页面和推送、接收邮箱可收信。`/health` 只反映 API 状态。

### 首个管理员与客户

已开通管理员且未启用外部 SMTP 的站点，可直接从管理后台[生成单人和批量邀请码](./trial-accounts.md)。手动分发不读取 Mailpit、不发送邮件。邮箱重置仅用于经邮件邀请验证的账户。默认 30 个名额中，首位管理员占用 1 个。

1. 在空库设置 `TRIAL_ADMIN_EMAIL` 为管理员本人可收信的邮箱，运行 `customer exec -T api python launch.py trial-invite --email "$TRIAL_ADMIN_EMAIL"`。首邀重发使之前的首邀失效，首位账户注册后该命令关闭。
2. 收件人通过试用站点的注册入口输入受邀邮箱、邮件中的一次性邀请码及 12–128 位密码。邀请码 24 小时内有效。注册完成后先核实该用户身份，再在受控主机运行 `customer exec -T api python launch.py admin --email "$TRIAL_ADMIN_EMAIL" --grant`。授予角色后需重新登录。不要把验证码、密码、完整邮箱列表或会话写入工单。
3. 管理员在后台的「客户试用邀请」中输入目标邮箱和自己的当前密码，可查看待注册状态、重发或撤销邀请。重发替换旧码，撤销释放待注册名额。发送结果不明确时先刷新列表核对。用户需单独获得正确的站点地址。
4. 客户忘记密码时在登录页申请邮箱重置码，15 分钟内在原站点设置新密码。检查旧会话失效及新密码可登录。需要退出试用时，在管理后台按邮箱查找用户，填写原因并停用。停用保留账户与历史，仍占已注册名额。

### 停用、升级和恢复

- 先停止新邀请并撤销待注册邀请。紧急下线可先 `customer stop edge` 阻断入口。验证停止访问后运行 `customer down`，保留全部命名卷。不要使用 `--volumes` 或全局清理命令。
- 升级前记录发布版本、项目名称与卷清单。关停后对同一时间点的所有持久卷做加密备份，涵盖数据库、各服务登录文件、验证器密钥及 Caddy 数据，并单独保管 SMTP 配置。恢复时先在隔离机验证同版本、整组卷和密钥的可用性，再切回入口。数据库已迁移时，回滚需同时恢复升级前的数据与对应版本。
- 恢复后复核角色、登录撤销、模拟订单回执、账务对账以及 HTTPS/WSS，确认后再发新邀请。离线脚本只证明原卷重建容器后的持久性，独立恢复机、外部邮件、域名续期、外网访问与连续运行仍需现场记录。
