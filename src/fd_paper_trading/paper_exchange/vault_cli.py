"""Interactive, host-only setup. Never accept secret arguments, files, clipboard or redirected stdin."""
import argparse
import getpass
import sys
import time
import warnings
from datetime import UTC, datetime
from uuid import UUID

from .vault_admin import publish
from .vault_store import Profile, VaultError, load

MESSAGES = {
    "configuration": "配置无效。请检查本机目录权限、站点、交易对、额度和账户是否重复。",
    "invalid": "凭据格式不正确。只读和交易密钥必须分开。",
    "missing": "系统凭据缺失，请重新轮换。",
    "expired": "到期时间必须晚于当前时间。",
    "conflict": "账户已变更，请重新打开向导核对。",
    "duplicate": "该密钥已用于其他账户或环境，不能重复使用。",
    "unavailable": "无法使用系统凭据库。请在本机解锁后重试，程序不会写入明文文件。",
}


def hidden(label):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(label + "（隐藏输入） ")


def yes(question):
    return input(question + " [y/N] ").strip().lower() == "y"


def option(prompt, choices, default):
    answer = input(f"{prompt} [{default}] ").strip().lower() or default
    if answer not in choices:
        raise VaultError("configuration")
    return answer


def registered_site(default="global"):
    return option("本人账户注册站点 global / us / eea", ("global", "us", "eea"), default)


def setup(mode, owner, prior):
    if prior:
        fields = prior.model_dump(mode="json", exclude={"version", "changes", "expires_at"})
        live, venue, site = not prior.demo, prior.venue, prior.site
        if prior.revoked and prior.demo and venue == "okx":
            fields["site"] = site = registered_site(site)
    else:
        live = mode == "public" and option("账户类型 demo 模拟盘 / live 外部账户", ("demo", "live"), "demo") == "live"
        venue = option("交易所 okx / binance", ("okx", "binance"), "okx")
        site = registered_site() if venue == "okx" else "global"
        fields = dict(venue=venue, site=site, owner=owner, id=venue)
        if live:
            fields.update(id=input("账户别名（小写英文开头） ").strip(), uid=hidden("交易所 UID"))
    if not prior or yes("重新选择权限、额度、交易对和订阅？回车保留原设置。"):
        fields = {k: fields[k] for k in ("owner", "id", "uid", "venue", "site") if k in fields}
        if live and yes("另行配置独立交易密钥？仅配置读取请按回车。"):
            fields.update(trade=True, max_order=input("单笔上限 USDT ").strip(),
                          max_daily=input("每日上限 USDT ").strip())
            if venue == "okx" and site == "global" and yes("允许单向永续？"):
                fields.update(allow_swap=True, max_leverage=int(input("最大杠杆倍数 ")))
            fields["allow_auto"] = yes("允许后续单独授权自动计划？")
        symbols = input("现货候选列表 [BTCUSDT,ETHUSDT] ").strip()
        if symbols:
            fields["spot_symbols"] = [s.strip().upper() for s in symbols.split(",")]
        fields["private_stream"] = yes("允许服务启动后建立私有订阅并自动核对？")
    default = "保留原期限" if prior and prior.expires_at else "0"
    if prior and prior.expired():
        default = "已过期，需重新填写"
    answer = input(f"本机有效天数，0 表示不设本机期限 [{default}] ").strip()
    if not answer and prior and prior.expires_at:
        if prior.expired():
            raise VaultError("expired")
        return Profile(**fields, expires_at=prior.expires_at)
    days = int(answer or "0")
    if not 0 <= days <= 36500:
        raise VaultError("expired")
    return Profile(**fields, expires_at=int(time.time()) + days * 86400 if days else None)


def label(p):
    expiry = datetime.fromtimestamp(p.expires_at, UTC).isoformat() if p.expires_at else "无本机期限"
    state = "已撤销" if p.revoked else "已过期" if p.expired() else "已配置" if p.changes else "待保存"
    scope = "模拟盘" if p.demo else "外部账户 · 读取和交易" if p.trade else "外部账户 · 只读"
    return f"{p.id} · {p.venue} / {p.site} · {scope} · {state} · {expiry}"


def wizard(mode, owner):
    print("本机交易所连接向导 · " + ("公开行情实例" if mode == "public" else "练习实例"))
    print("只管理本机系统凭据库。不会连接交易所、自动授权交易或撤销交易所端密钥。")
    index = load(mode)
    profiles = [p for p in index.profiles if p.owner == owner]
    for i, p in enumerate(profiles, 1):
        print(i, label(p))
    action = option("1 添加 / 2 轮换 / 3 撤销 / 4 重试清理旧凭据 / 0 退出", tuple("01234"), "0")
    if action == "0":
        return
    if action == "4":
        result = publish(mode)
    else:
        prior = None
        if action != "1":
            position = int(input("选择上方账户序号 "))
            if not 1 <= position <= len(profiles):
                raise VaultError("configuration")
            prior = profiles[position - 1]
        if action == "3":
            print(label(prior))
            print("撤销后不能继续查询或撤销远端订单，请先核对未结委托。")
            if input("仅撤销本机凭据，输入 REVOKE 确认 ") != "REVOKE":
                return
            result = publish(mode, prior, previous=prior)
        else:
            profile = setup(mode, owner, prior)
            print(label(profile), " / ".join(profile.spot_symbols))
            if profile.trade:
                print("单笔 / 每日上限 USDT", profile.max_order, "/", profile.max_daily,
                      "永续杠杆", profile.max_leverage if profile.allow_swap else "禁用",
                      "自动计划", "可申请" if profile.allow_auto else "禁用")
            print("私有订阅", "已选择" if profile.private_stream else "禁用")
            print("轮换需整组输入。请核实所属站点和账户，禁用转账、提现权限。")
            print("模拟盘更换 API Key 后无法管理旧密钥绑定的订单，请先核对原单。")
            if input("将保存到当前系统用户的凭据库，输入 SAVE 确认 ") != "SAVE":
                return
            fields = ["API Key", "Secret Key"] + (["Passphrase"] if profile.venue == "okx" else [])
            roles = ["模拟"] if profile.demo else (["只读", "交易"] if profile.trade else ["只读"])
            inputs = [[hidden(f"{role} {field}") for field in fields] for role in roles]
            result = publish(mode, profile, previous=prior, inputs=inputs)
    print("本机配置已更新。服务需启用 -UseExchangeVault 才会读取。请在页面重新核对账户和权限。")
    if result.cleanup:
        print("部分旧凭据仍待物理删除。解锁凭据库后请用选项 4 重试。")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "请使用 --mode 和 --owner。不要在参数中输入凭据。\n")


def main():
    parser = Parser(description="管理本机交易所系统凭据库", allow_abbrev=False)
    parser.add_argument("--mode", required=True, choices=("practice", "public"))
    parser.add_argument("--owner", required=True, type=UUID, help="本机用户 UUID")
    args = parser.parse_args()
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("请直接在本机交互终端运行，不接受重定向输入。", file=sys.stderr)
        return 2
    try:
        wizard(args.mode, args.owner)
        return 0
    except VaultError as error:
        print(MESSAGES.get(str(error), MESSAGES["unavailable"]), file=sys.stderr)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("已取消输入。", file=sys.stderr)
    except Exception:
        print(MESSAGES["configuration"], file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
