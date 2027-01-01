import { useT } from "./language";
import { usePublicSignup, useTrial } from "./TrialProvider";
import { trialText } from "./locales/trial";
import { trialHomeText } from "./locales/trialHome";
import { useExchange } from "./data";

export function FAQ({ compact = false }: { compact?: boolean }) {
  const t = useT();
  const trial = useTrial(), w = trialText(t);
  const publicSignup = usePublicSignup();
  const source = useExchange().snapshot?.source;
  if (trial === undefined) return null;
  const mixed = source === "trial_quotes";
  const questions = [
    [t("如何开始下单？", "How do I get started?"),
      trial ? w(publicSignup ? "publicStart" : "activation") + " " + w("scope") : t("注册本机账户后，你会获得 10,000 USDT 账户额度。可买卖现货、开立永续合约或买入期权。三种交易共用一个账户钱包。", "Register locally for 10,000 USDT. Spot, perpetuals and long options all draw on the same balance.")],
    [t("哪些市场可以交易？", "Which markets are available?"),
      mixed ? trialHomeText(t)("markets") + " " + trialHomeText(t)("contract") + " " + trialHomeText(t)("reference") :
      trial ? t("可用交易对和交易时段以行情页为准。请先核对报价状态。", "Check the Markets page for available pairs, sessions and quote status.") :
      t("离线模式有 27 个交易对，公开行情模式暂缺 XGUSD。加密货币全天开放，其余按 UTC 工作日更新。公开报价过期时仅可撤单。离线模式周末仍可卖出或平仓。", "27 pairs offline. Public mode excludes XGUSD. Crypto trades every day and other assets update on UTC weekdays. Stale public data allows cancellation only. Offline weekend sales and closes are allowed.")],
    [t("行情和盘口来自哪里？", "Where do prices and depth come from?"),
      mixed ? trialHomeText(t)("pricing") + " " + t("加密货币采用行情源的滚动统计。股票、商品和外汇使用最近 96 根已收盘的 15 分钟 K 线，缺失时显示横线。外汇没有成交量。", "Crypto uses rolling provider statistics. Stocks, commodities and FX use the last 96 closed 15-minute candles. A dash indicates incomplete history. FX has no volume data.") :
      trial ? (source === "local_synthetic" ? t("站内报价使用可回放的合成行情和估算盘口。", "This workspace uses replayable synthetic prices and an estimated depth.") :
        t("正在确认行情来源。报价不可用时请等待恢复。", "Checking the price source. Wait for quotes to resume if unavailable.")) :
      t("离线模式每 2 秒生成一笔可回放行情。外部行情模式读取 Binance 现货深度和 Yahoo 分钟参考价，商品使用期货参考，非加密品种估算盘口。两种模式的账户独立，报价过期暂停成交。市价余量取消，限价余量保留。", "Offline ticks replay at 2s. Public mode uses Binance spot depth and Yahoo bars with estimated non-crypto liquidity. Commodities reference futures. Separate wallets. Stale feeds pause fills. Limit remainders rest and market remainders cancel.")],
    [t("余额和手续费怎么算？", "How are fees and balances calculated?"),
      t("站内 1 USDT 固定折合 1 USD 或 150 JPY。现货单边费率 0.1%，永续开仓和平仓各 0.04%。买入限价单冻结委托额和手续费，卖出挂单冻结持仓。撤单后释放。", "On this platform, 1 USDT equals 1 USD or 150 JPY. Spot costs 0.1% per fill. Perpetuals cost 0.04% each way. Limit buys reserve cash and fees, while limit sells lock holdings. Cancelling releases them.")],
    [t("合约和期权如何结算？", "How are derivatives settled?"),
      t("永续支持逐仓或全仓，维持保证金率按风险限额分档。资金费每 8 小时按动态费率结算，正值多付空收，负值空付多收。欧式期权到期按内在价值结算。", "Perpetuals use isolated or cross margin and tiered maintenance. Funding settles every eight hours. Longs pay at positive rates and shorts at negative rates. European options settle at intrinsic value on expiry.")],
    [t("怎么跟单？", "How does copy trading work?"),
      t("关注只会收藏交易员。示例和社区策略在每根 4 小时 K 线收盘后检查现货信号。逐笔跟单另需授权，只跟随订阅后的指定现货或合约成交。每个计划使用独立账户额度，暂停后仍可减仓。", "Watch a trader to bookmark them. Example and community strategies check spot signals at each 4-hour close. Copy fills uses a separate opt-in and only follows later fills in the selected spot or perpetual market. Plans have separate budgets. Paused plans can still reduce positions.")],
    [t("如何管理账户额度？", "How do I manage my account balance?"),
      trial ? t("在钱包查看可用余额和交易流水。挂单会冻结对应余额或持仓，撤单后释放。", "See available balances and history in Wallet. Open orders reserve funds or holdings until cancelled or filled.") :
        t("在钱包增加账户额度，再从资金账户划转至交易账户。内部划转不改变净损益。重置前请先撤单、平仓、结束跟单并兑换其他币种。重置后历史流水仍可查。", "Increase the account credit in Wallet, then transfer it from Funding to Trading. Internal transfers leave net P&L unchanged. Cancel orders, close positions, stop copies and convert other balances before resetting. Your transaction history is kept.")],
    [t("关闭浏览器后订单还在吗？", "Do orders survive closing the browser?"),
      trial ? w("persistence") : t("订单和流水保存在本机数据库。服务运行时按报价自动撮合，重启会回放已有的报价记录。外部行情中断时，停更期间的价格无法还原。账户额度无现金价值，不能转到经典工作台。", "Orders and cash history persist locally. The server processes open orders and replays recorded quotes after restarts. Public feed gaps cannot be reconstructed. Account balance cannot be cashed out or moved to the classic workspace.")],
  ];
  return <section className="faq" id={compact ? undefined : "faq"}>
    <h2>{compact ? t("帮助中心", "Help center") : t("关于 FD Paper", "About FD Paper")}</h2>
    {questions.map(([title, body], index) => <details key={title} open={index === 0}>
      <summary>{title}</summary><p>{body}</p>
    </details>)}
  </section>;
}
