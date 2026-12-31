import { useQuery } from "@tanstack/react-query";
import { IconArrowRight, IconCheck, IconMessageCircle, IconWallet } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import hero from "./art/hero.webp";
import { useExchange } from "./data";
import { fmt, utc } from "./format";
import { useT } from "./language";
import { trialText } from "./locales/trial";
import { trialHomeText } from "./locales/trialHome";
import { pages } from "./routes";
import { usePublicSignup } from "./TrialProvider";
import { Loading } from "./ui";
import "./trial-home.css";

type Progress = {
  email_verified: boolean;
  verified_at: number;
  login_at: number | null;
  funded_at: number | null;
  first_order_at: number | null;
  grant: string;
  currency: "USDT";
};

async function readProgress(signal: AbortSignal) {
  const { data } = await api.get<Progress>("/exchange/trial/progress", { signal, timeout: 8000 });
  // An incomplete receipt must not prompt a repeat order or crash date rendering.
  const timestamp = (at: number | null) => at !== null && Number.isSafeInteger(at) && at >= 0 && at < 8.64e12;
  if (data?.currency !== "USDT" || !(Number(data.grant) > 0) || !timestamp(data.verified_at) ||
      [data.login_at, data.funded_at, data.first_order_at].some(at => at !== null && !timestamp(at))) {
    throw new Error("Invalid trial progress");
  }
  return data;
}

function CreditInfo({ grant }: { grant?: string }) {
  const t = useT(), w = trialHomeText(t);
  return <details className="trial-credit">
    <summary>{w("funding")}</summary>
    <p>{grant ? w("explain").replace("{grant}", fmt(grant, 2, true) + " USDT") : trialText(t)("guestCredit")}</p>
  </details>;
}

function Steps({ progress }: { progress: Progress }) {
  const t = useT(), w = trialHomeText(t);
  const steps = [
    { name: trialText(t)(progress.email_verified ? "verified" : "activated"), time: progress.verified_at },
    { name: w("credit"), time: progress.funded_at },
    { name: w("submitted"), time: progress.first_order_at },
  ];
  const current = steps.findIndex(step => step.time === null);
  const count = steps.filter(step => step.time !== null).length;
  return <section aria-label={w("progress")} className="trial-steps panel">
    <h2>{w("progress")}<span>{count} / {steps.length}</span></h2>
    <ol>
      {steps.map(({ name, time }, i) => <li key={i} aria-current={current === i ? "step" : undefined}>
        <span aria-hidden="true">{time !== null ? <IconCheck size={18} /> : i + 1}</span>
        <div>
          <b>{name}</b>
          {time !== null && <time dateTime={new Date(time * 1000).toISOString()}>{utc(time, true)} UTC</time>}
        </div>
      </li>)}
    </ol>
  </section>;
}

function CustomerGuide() {
  const t = useT(), w = trialHomeText(t);
  const publicSignup = usePublicSignup();
  const { portfolio, offline, walletFailed, refresh } = useExchange();
  const owner = portfolio?.user.id;
  // A wallet may have been reset or its first ledger page archived. Refresh
  // against durable milestones when returning here or receiving a new sequence.
  const query = useQuery({
    queryKey: ["exchange", "trial-progress", owner, portfolio?.sequence],
    enabled: !!owner && !walletFailed && !offline,
    queryFn: ({ signal }) => readProgress(signal),
    retry: false, gcTime: 0, refetchOnMount: "always",
  });
  const progress = query.data;
  const feedback = <Link className="trial-feedback" to={pages.support + "?feedback=1"}>
    <IconMessageCircle size={18} />{w("feedback")}
  </Link>;
  if (query.isError || query.isPaused || walletFailed || offline) {
    return <div className="trial-unavailable">
      <h1>{w("failed")}</h1>
      <div className="hero-actions">
        <button className="outline" onClick={() => {
          if (walletFailed || offline || !owner) refresh();
          else void query.refetch();
        }}>{t("刷新", "Refresh")}</button>
        {feedback}
      </div>
    </div>;
  }
  if (!progress || !portfolio) return <Loading />;
  const placed = progress.first_order_at !== null;
  const funded = progress.funded_at !== null;
  return <>
    <div>
      <strong className="trial-brand">{w(publicSignup ? "publicBrand" : "brand")}</strong>
      <h1>{w(placed ? "first" : funded ? "funded" : "start")}</h1>
      <p>{w(placed ? "receipt" : funded ? "orderGuide" : "beforeFunding")}</p>
      {funded && <Link className="trial-balance" to={pages.wallet}>
        <IconWallet size={18} />{w("current")}
        <b>{fmt(portfolio.risk?.spendable ?? portfolio.available)} {progress.currency}</b>
      </Link>}
      <div className="hero-actions">
        <Link className="primary" to={placed ? pages.orders : funded ? pages.quick + "/BTCUSDT" : pages.wallet}>
          {placed ? w("history") : funded ? w("trade") : t("我的钱包", "My wallet")}<IconArrowRight size={18} />
        </Link>
        {feedback}
      </div>
      <CreditInfo grant={progress.grant} />
      {publicSignup && progress.email_verified === false && !placed &&
        <Link to={pages.security} className="trial-feedback">{w("recovery")}</Link>}
    </div>
    <Steps progress={progress} />
  </>;
}

export function TrialHome() {
  const t = useT(), w = trialHomeText(t);
  const { signedIn, snapshot } = useExchange();
  const publicSignup = usePublicSignup();
  const grant = snapshot?.rules.grant ?? "10000";
  return <section className="hero trial-home">
    {signedIn ? <CustomerGuide /> : <>
      <div>
        <strong className="trial-brand">{w(publicSignup ? "publicBrand" : "brand")}</strong>
        <h1>{w("welcome")}</h1>
        <p>{w(snapshot?.source === "trial_quotes" ? "quotesIntro" : "description")}</p>
        <div className="hero-actions">
          <Link className="primary" to="/register">{publicSignup ? t("注册", "Sign up") : trialText(t)("signup")}<IconArrowRight size={18} /></Link>
          <Link className="outline" to="/login">{t("登录", "Log in")}</Link>
          {publicSignup ? <Link className="trial-feedback" to="/markets">{w("browseMarkets")}</Link>
            : <Link className="trial-feedback" to="/trade/BTCUSDT#order">{t("先看订单示例", "Explore an order")}</Link>}
        </div>
        <small>{publicSignup ? w("signupCredit").replace("{grant}", fmt(grant, 2, true) + " USDT") : trialText(t)("activation")}</small>
        <CreditInfo grant={publicSignup ? grant : undefined} />
      </div>
      <img src={hero} width="1774" height="887" alt="" />
    </>}
  </section>;
}
