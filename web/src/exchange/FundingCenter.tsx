import { IconArrowDownLeft, IconArrowUpRight, IconChevronRight, IconHistory, IconId, IconWallet } from "@tabler/icons-react";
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

const services = [
  { id: "identity", hint: undefined, Icon: IconId },
  { id: "deposit", hint: "depositHint", Icon: IconArrowDownLeft },
  { id: "withdraw", hint: "withdrawHint", Icon: IconArrowUpRight },
] as const;

export default function FundingCenter() {
  const t = useT();
  const [params] = useSearchParams();
  const locale = params.get("lang");
  const portuguese = locale === "pt-BR" || (!locale && /^pt(?:-|$)/i.test(navigator.language));
  const w = fundingText(t, portuguese);
  const current = services.find(({ id }) => id === params.get("service")) ?? services[0];
  const CurrentIcon = current.Icon;

  function destination(key: string, value: string) {
    const next = new URLSearchParams(params);
    next.set(key, value);
    return pages.funding + "?" + next.toString();
  }

  return <Protected>{wallet => <section className="funding-center" lang={portuguese ? "pt-BR" : undefined} aria-labelledby="funding-title">
    <header className="funding-header">
      <div>
        <h1 id="funding-title">{w("title")}</h1>
        <p>{w("intro")}</p>
      </div>
      <Link className="outline funding-language" lang={portuguese ? undefined : "pt-BR"} to={destination("lang", portuguese ? "site" : "pt-BR")}>
        {portuguese ? w("siteLanguage") : "Português (Brasil)"}
      </Link>
    </header>
    <div className="funding-layout">
      <nav className="panel funding-services" aria-label={w("services")}>
        <h2>{w("services")}</h2>
        {services.map(({ id, hint, Icon }) =>
          <Link key={id} to={destination("service", id)} aria-current={current.id === id ? "page" : undefined}>
            <span className="funding-icon" aria-hidden="true"><Icon size={21} /></span>
            <span className="funding-service-copy"><strong>{w(id)}</strong>{hint && <small>{w(hint)}</small>}</span>
            <IconChevronRight size={17} aria-hidden="true" />
          </Link>)}
      </nav>
      <section className="panel funding-detail" aria-labelledby="funding-detail-title">
        <div className="funding-detail-top">
          <span className="funding-icon" aria-hidden="true"><CurrentIcon size={26} /></span>
        </div>
        <div>
          <h2 id="funding-detail-title">{w(current.id)}</h2>
          {current.hint && <p>{w(current.hint)}</p>}
        </div>
        {current.id === "identity" ? <IdentityStatus owner={wallet.user.id} portuguese={portuguese} canSubmit={!wallet.user.is_admin} /> :
          <RealFundingCustomer key={wallet.user.id + ":" + current.id} owner={wallet.user.id} portuguese={portuguese}
            service={current.id} fallback={current.id === "deposit" ?
              <NileDeposits owner={wallet.user.id} portuguese={portuguese} /> :
              <NileWithdrawals owner={wallet.user.id} portuguese={portuguese} />} />}
      </section>
      {current.id === "identity" && <section className="panel funding-records">
        <div className="funding-secondary-icon" aria-hidden="true"><IconHistory size={20} /></div>
        <div><h2>{w("records")}</h2><p>{w("empty")}</p></div>
      </section>}
      <section className="panel funding-practice">
        <div className="funding-secondary-icon" aria-hidden="true"><IconWallet size={20} /></div>
        <div><h2>{w("wallet")}</h2><p>{w("separated")}</p></div>
        <Link className="outline" to={pages.wallet}>{w("wallet")} <IconChevronRight size={16} aria-hidden="true" /></Link>
      </section>
    </div>
  </section>}</Protected>;
}
