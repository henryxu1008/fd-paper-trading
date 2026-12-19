import { useT } from "./language";

export function FAQ({ compact = false }: { compact?: boolean }) {
  const t = useT();
  const questions = [
    [t("如何开始模拟交易？", "How do I get started?"),
      t("注册本机账户后，你会获得 10,000 USDT 练习金。选好交易对后，可买卖现货、开立逐仓合约或买入期权。三种交易共用一个模拟钱包。", "Register locally for 10,000 practice USDT. Spot, isolated perpetuals and long options all draw on the same balance.")],
    [t("哪些市场可以交易？", "Which markets are available?"),
      t("共 27 个交易对。加密货币全天开放。商品、股票和外汇按练习日历在周一至周五开放，周末只可卖出现货或平仓。时间统一为 UTC，不模拟节假日。", "There are 27 pairs. Crypto is available 24/7. Commodities, stocks and FX follow a weekday practice calendar. Weekends allow sales and closes only. Times are UTC. Holidays are not modeled.")],
    [t("行情和盘口来自哪里？", "Where do prices and depth come from?"),
      t("本机每 2 秒生成一笔模拟成交。K 线、报价和撮合共用这条价格序列。盘口数量用于演示深度，市价单按最优对手价一次成交，不模拟排队和部分成交。涨跌幅对比上一交易日同时刻。", "Local simulation generates a print every two seconds. Charts and matching share this tape. Depth sizes illustrate liquidity. Market orders fill fully at the best opposite quote without queueing. Changes compare with the same time on the previous trading day.")],
    [t("练习金和手续费怎么算？", "How are fees and balances calculated?"),
      t("练习中 1 USDT 固定折合 1 USD 或 150 JPY。现货单边费率 0.1%，永续开仓和平仓各 0.04%。买入限价单冻结委托额和手续费，卖出挂单冻结持仓。撤单后释放。", "In this exercise, 1 USDT equals 1 USD or 150 JPY. Spot costs 0.1% per fill. Perpetuals cost 0.04% each way. Limit buys reserve cash and fees, while limit sells lock holdings. Cancelling releases them.")],
    [t("合约和期权如何结算？", "How are derivatives settled?"),
      t("永续按每笔逐仓持有，维持保证金率为 0.5%，不计资金费。触及强平价时按当时盘口结算。欧式期权仅支持买方，权利金按练习费率收取，到期按标的价格与行权价的正向差额结算。", "Each perpetual has isolated margin with 0.5% maintenance and no funding. Liquidation settles at the prevailing bid or ask. European options are long-only with a preset practice premium and settle for intrinsic value at expiry.")],
    [t("怎么跟单？", "How do I follow demo traders?"),
      t("在「更多」中打开「模拟跟单」，查看演示交易员近三周的模拟收益、回撤和成交笔数。登录后点击「跟单」，即可在「我的跟单」追踪表现或取消关注。关注不会自动下单。", "Open Demo traders under More to compare three weeks of simulated returns, drawdowns and trades. Log in and choose Follow. Your Following list tracks results without placing orders.")],
    [t("关闭浏览器后订单还在吗？", "Do orders survive closing the browser?"),
      t("订单和流水保存在本机数据库。服务运行时按报价自动撮合，重启会回放期间的触价和到期事件。练习金没有现金价值，不能充提或转到经典工作台。", "Orders and cash history persist locally. The server processes open orders and replays crossings and expiries after restarts. Practice funds cannot be cashed out or moved to the classic workspace.")],
  ];
  return <section className="faq" id={compact ? undefined : "faq"}>
    <h2>{compact ? t("帮助中心", "Help center") : t("关于 FD Paper", "About FD Paper")}</h2>
    {questions.map(([title, body], index) => <details key={title} open={index === 0}>
      <summary>{title}</summary><p>{body}</p>
    </details>)}
  </section>;
}
