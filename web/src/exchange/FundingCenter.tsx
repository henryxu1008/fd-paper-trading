import { IconArrowDownLeft, IconArrowUpRight, IconChevronRight, IconHeadset, IconId, IconWallet, IconUserCircle, IconShieldCheck, IconInfoCircle } from "@tabler/icons-react";
import { Link, useSearchParams } from "react-router-dom";
import { useT } from "./language";
import { fundingText } from "./locales/funding";
import { pages } from "./routes";
import { Protected } from "./Wallet";
import { IdentityStatus } from "./IdentityStatus";
import { NileDeposits } from "./NileDeposits";
import { NileWithdrawals } from "./NileWithdrawals";
import { RealFundingCustomer } from "./RealFunding";
import "./funding.css";
import "./funding-home.css";

const services = [
  { id: "identity", hint: "identitySummary", Icon: IconId },
  { id: "deposit", hint: "depositSummary", Icon: IconArrowDownLeft },
  { id: "withdraw", hint: "withdrawSummary", Icon: IconArrowUpRight },
] as const;

export default function FundingCenter() {
  const t = useT();
  const [params] = useSearchParams();
  const w = fundingText(t);
  const current = services.find(({ id }) => id === params.get("service")) ?? services[0];
  const CurrentIcon = current.Icon;

  function destination(service: string) {
    const next = new URLSearchParams(params);
    next.delete("lang");
    next.set("service", service);
    return pages.funding + "?" + next.toString();
  }

  const local = ["localhost","127.0.0.1","[::1]"].includes(window.location.hostname);
  return <Protected>{wallet => <section className="funding-center fc-home" aria-labelledby="funding-title">
    <header className="funding-header">
      <div><h1 id="funding-title">{w("title")}</h1><p>{w("intro")}</p></div>
      <Link to="/account"><IconUserCircle size={18}/>{t("账户中心","Account")}<IconChevronRight size={15}/></Link>
    </header>
    <nav className="panel funding-services" aria-label={w("services")}>
      {services.map(({ id, hint, Icon }) =>
        <Link key={id} to={destination(id)} aria-current={current.id === id ? "page" : undefined}>
          <span className="funding-icon" aria-hidden="true"><Icon size={23} /></span>
          <span className="funding-service-copy"><strong>{w(id)}</strong><small>{w(hint)}</small></span>
          <IconChevronRight size={17} aria-hidden="true" />
        </Link>)}
    </nav>
    <div className="funding-layout">
      <section className="panel funding-detail" aria-labelledby="funding-detail-title">
        <div className="funding-transfer-heading">
          <CurrentIcon size={23} aria-hidden="true"/>
          <h2 id="funding-detail-title">{w(current.id)}</h2>
          {current.id!=="identity" && <span className="fc-token">USDT</span>}
        </div>
        {local && current.id!=="identity" && <div className="fc-local"><IconInfoCircle size={17}/>{w("preview")}</div>}
        {current.id === "identity" ? <IdentityStatus key={wallet.user.id} owner={wallet.user.id} canSubmit={!wallet.user.is_admin} /> :
          <RealFundingCustomer key={wallet.user.id + ":" + current.id} owner={wallet.user.id}
            service={current.id} fallback={current.id === "deposit" ?
              <NileDeposits owner={wallet.user.id} /> :
              <NileWithdrawals owner={wallet.user.id} />} />}
      </section>
      <aside className="fc-side">
        <section className="panel fc-wallet">
          <h2><IconWallet size={21}/>{w("wallet")}</h2>
          <p>{w("separated")}</p>
          <Link className="outline" to={pages.wallet}>{t("我的钱包","My wallet")} <IconChevronRight size={16} aria-hidden="true" /></Link>
        </section>
        <div className="panel fc-help">
          <Link to="/security"><IconShieldCheck size={20}/>{t("安全中心","Security")}<IconChevronRight size={16}/></Link>
          <Link to="/support"><IconHeadset size={20}/>{t("在线客服","Support")}<IconChevronRight size={16}/></Link>
        </div>
      </aside>
    </div>
  </section>}</Protected>;
}
