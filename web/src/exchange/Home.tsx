import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { CircularProgressbar, buildStyles } from "react-circular-progressbar";
import "react-circular-progressbar/dist/styles.css";
import { IconChartCandle, IconCoins, IconShieldCheck } from "@tabler/icons-react";
import { useExchange } from "./data";
import { useT } from "./language";
import { ModeRoute, useTrial } from "./TrialProvider";
import { TrialHome } from "./TrialHome";
import { trialHomeText } from "./locales/trialHome";
import { fmt } from "./format";
import { Ticker } from "./Shell";
import { InstallButton } from "./Install";
import { FirstTrade } from "./FirstTrade";
import { Markets, Trending } from "./Markets";
import { rankedMove } from "./MarketScanner";
import { FAQ } from "./help";
import hero from "./art/hero.webp";
import shield from "./art/shield.webp";
import mobile from "./art/mobile.webp";

function Distribution() {
  const t = useT();
  const { snapshot, stale } = useExchange();
  const rows = snapshot?.markets.flatMap(m =>
    !stale && m.observed_at && m.change_pct != null && (snapshot.source !== "trial_quotes" || rankedMove(m, stale)) ? [m.change_pct] : []) ?? [];
  const groups = [
    { name: t("跌幅超过 1%", "Down over 1%"), color: "#9f8afa", count: rows.filter(pct => pct < -1).length },
    { name: t("涨跌在 1% 以内", "Within ±1%"), color: "#16c98a", count: rows.filter(pct => Math.abs(pct) <= 1).length },
    { name: t("涨幅超过 1%", "Up over 1%"), color: "#f5a623", count: rows.filter(pct => pct > 1).length },
  ];
  if (!rows.length) return null;
  return <section className="distribution">
    <h2>{t("24 小时市场涨跌分布", "24-hour market breadth")}</h2>
    <p>{snapshot?.source === "trial_quotes" ? trialHomeText(t)("stats") + " · " + rows.length :
      t("全部 {count} 个交易对", "All {count} pairs").replace("{count}", String(rows.length))}</p>
    <div>{groups.map(({ name, count, color }) => {
      const pct = Math.round(count / rows.length * 100);
      return <div key={name}>
        <h3>{name}</h3>
        <CircularProgressbar value={count} maxValue={rows.length} text={pct + "%"} circleRatio={0.75} strokeWidth={8}
          styles={buildStyles({ rotation: 0.625, pathColor: color, trailColor: "#282d37", textColor: "#eaecef", textSize: "22px" })} />
        <span>{count} {t("个交易对", "pairs")}</span>
      </div>;
    })}</div>
    <small>{t("按最近可用报价统计，不含未报价的品种。", "Based on the last available prices. Unquoted pairs excluded.")}</small>
  </section>;
}

function PracticeHero() {
  const t = useT();
  const { signedIn, portfolio } = useExchange();
  const [email, setEmail] = useState("");
  const navigate = useNavigate();
  return <section className="hero">
      <div>
        <h1>{t("一个账户，模拟全球交易", "One account, explore global markets")}</h1>
        <p>{t("大宗商品、加密货币、股票、外汇共 27 个交易对，支持现货、永续合约和期权。",
          "Practice spot, perpetuals and options with virtual funds across 27 commodity, crypto, stock and forex pairs.")}</p>
        {signedIn ? <>
          <div className="hero-actions"><Link className="primary" to="/trade/BTCUSDT">{t("进入交易", "Start trading")}</Link>
            <Link className="outline" to="/wallet">{t("我的钱包", "My wallet")}</Link></div>
          <small>{t("可用练习金", "Available")} {fmt(portfolio?.risk?.spendable ?? portfolio?.available)} USDT</small>
          <FirstTrade />
        </> : <>
          <form className="signup" onSubmit={e => { e.preventDefault(); navigate("/register", { state: { email } }); }}>
            <input aria-label={t("邮箱", "Email")} type="email" maxLength={320} value={email} onChange={e => setEmail(e.target.value)}
              placeholder={t("输入邮箱，开始练习", "Enter your email to get started")} />
            <button className="primary" type="submit">{t("注册", "Sign up")}</button>
          </form>
          <small>{t("注册即获 10,000 模拟 USDT，不涉及真实资金", "Get 10,000 virtual USDT on sign-up. No real money.")}</small>
        </>}
      </div>
      <img src={hero} width="1774" height="887" alt={t("全球市场与交易走势", "Global markets and a candlestick chart")} />
    </section>;
}

export default function Home() {
  const t = useT();
  const trial = useTrial();
  return <div className="homepage">
    <Ticker hidePerpLabel />
    <ModeRoute>{trial ? <TrialHome /> : <PracticeHero />}</ModeRoute>
    <Trending />
    <Markets home />
    <section className="why">
      <img loading="lazy" src={shield} width="1536" height="1024" alt="" />
      <div><h2>{t("为什么选择 FD Paper", "Why FD Paper")}</h2>
        <div><h3>{t("从行情看到成交", "From a quote to a fill")}</h3>
          <p>{t("逐档查看模拟成交明细。在同一页对照 K 线、盘口和最新成交。", "Compare candles, depth and prints on a single page. Review simulated fills at each level.")}</p></div>
        <div><h3>{t("一个钱包，四类市场", "One wallet, four markets")}</h3>
          <p>{t("从黄金、比特币到苹果和欧元，用同一笔练习金比较不同市场的波动。", "Compare gold, bitcoin, Apple and the euro with the same practice balance.")}</p></div>
        <div><h3>{t("每笔变动都有记录", "Trace every movement")}</h3>
          <p>{t("从挂单冻结到平仓结算，随时查看可用余额、持仓和资金流水。", "Review available funds, positions and cash changes from reservation to settlement.")}</p></div>
      </div>
    </section>
    <Distribution />
    <section className="facts">
      <h2>{t("用模拟资金验证交易想法", "Test ideas with virtual funds")}</h2>
      <div>
        <div className="panel"><b>10,000 USDT</b>{t("初始练习金", "Starting balance")}<IconCoins /></div>
        <div className="panel"><b>{t("6 个周期", "6 intervals")}</b>{t("1 分钟至日线", "One minute to daily")}<IconChartCandle /></div>
        <div className="panel"><b>{t("逐仓与全仓", "Isolated & cross")}</b>{t("按品种设置合约保证金模式", "Select a margin mode per market")}<IconShieldCheck /></div>
      </div>
    </section>
    <section className="mobile-info panel" id="app">
      <div><h2>{t("把 FD Paper 放到主屏幕", "Add FD Paper to your home screen")}</h2>
        <p>{t("在手机上切换交易、图表和盘口。登录后可直接查看持仓或订单，点击交易对名称即可切换品种。",
          "Switch between the ticket, chart and order book on your phone. Sign in for positions or orders. Tap the pair name to change markets.")}</p>
        <InstallButton className="primary" />
        <p>{trial !== false ? trialHomeText(t)("network") : t("安装后仍需连接本机服务才能查看行情和交易。", "After installation, connect to the local service for quotes and trading.")}</p>
      </div>
      <img loading="lazy" src={mobile} width="1024" height="1536" alt={t("手机上的行情图表", "Market charts on a phone")} />
    </section>
    <FAQ />
  </div>;
}
