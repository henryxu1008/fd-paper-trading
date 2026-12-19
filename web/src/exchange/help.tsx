import { useT } from "./language";

export function FAQ({ compact = false }: { compact?: boolean }) {
  const t = useT();
  const questions = [
    [t("如何开始模拟交易？", "How do I get started?"),
      t("注册本机账户后，你会获得 10,000 USDT 练习金。选好交易对后，可买卖现货、开立逐仓合约或买入期权。三种交易共用一个模拟钱包。", "Register locally for 10,000 practice USDT. Spot, isolated perpetuals and long options all draw on the same balance.")],
    [t("哪些市场可以交易？", "Which markets are available?"),
      t("离线模式有 27 个交易对，公开行情模式暂缺 XGUSD。加密货币全天开放，其余按 UTC 工作日更新。公开报价过期时仅可撤单。离线模式周末仍可卖出或平仓。", "27 pairs offline. Public mode excludes XGUSD. Crypto trades every day and other assets update on UTC weekdays. Stale public data allows cancellation only. Offline weekend sales and closes are allowed.")],
    [t("行情和盘口来自哪里？", "Where do prices and depth come from?"),
      t("离线模式每 2 秒生成一笔可回放行情。外部行情模式读取 Binance 现货深度和 Yahoo 分钟参考价，商品使用期货参考，非加密品种模拟盘口。两种模式的账户独立，报价过期暂停成交。市价余量取消，限价余量保留。", "Offline ticks replay at 2s. Public mode uses Binance spot depth and Yahoo bars with simulated non-crypto liquidity. Commodities reference futures. Separate wallets. Stale feeds pause fills. Limit remainders rest and market remainders cancel.")],
    [t("练习金和手续费怎么算？", "How are fees and balances calculated?"),
      t("练习中 1 USDT 固定折合 1 USD 或 150 JPY。现货单边费率 0.1%，永续开仓和平仓各 0.04%。买入限价单冻结委托额和手续费，卖出挂单冻结持仓。撤单后释放。", "In this exercise, 1 USDT equals 1 USD or 150 JPY. Spot costs 0.1% per fill. Perpetuals cost 0.04% each way. Limit buys reserve cash and fees, while limit sells lock holdings. Cancelling releases them.")],
    [t("合约和期权如何结算？", "How are derivatives settled?"),
      t("永续逐仓，维持保证金率 0.5%。每 8 小时按 0.01% 结算模拟资金费，多付空收。可追加保证金、部分平仓或设置止盈止损。买入的欧式期权到期按内在价值结算。", "Isolated margin with 0.5% maintenance. Longs pay shorts 0.01% every 8 hours. Top up margin, reduce size or protect exits. Long European options settle at intrinsic value.")],
    [t("怎么跟单？", "How do I follow demo traders?"),
      t("在「更多」中打开「模拟跟单」，查看演示交易员近三周的模拟收益、回撤和成交笔数。登录后点击「跟单」，即可在「我的跟单」追踪表现或取消关注。关注不会自动下单。", "Open Demo traders under More to compare three weeks of simulated returns, drawdowns and trades. Log in and choose Follow. Your Following list tracks results without placing orders.")],
    [t("关闭浏览器后订单还在吗？", "Do orders survive closing the browser?"),
      t("订单和流水保存在本机数据库。服务运行时按报价自动撮合，重启会回放已有的报价记录。外部行情中断时，停更期间的价格无法还原。练习金没有现金价值，不能充提或转到经典工作台。", "Orders and cash history persist locally. The server processes open orders and replays recorded quotes after restarts. Public feed gaps cannot be reconstructed. Practice funds cannot be cashed out or moved to the classic workspace.")],
  ];
  return <section className="faq" id={compact ? undefined : "faq"}>
    <h2>{compact ? t("帮助中心", "Help center") : t("关于 FD Paper", "About FD Paper")}</h2>
    {questions.map(([title, body], index) => <details key={title} open={index === 0}>
      <summary>{title}</summary><p>{body}</p>
    </details>)}
  </section>;
}
