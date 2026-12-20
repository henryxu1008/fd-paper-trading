import { IconKey } from "@tabler/icons-react";
import type { Credential } from "./connectionOrders";
import { utc } from "./format";
import { useT } from "./language";
import { vaultText } from "./locales/vault";
import "./credentials.css";

export function CredentialPanel({ owner, credential, managed, publicQuotes, demo }: {
  owner: string; credential?: Credential; managed?: boolean; publicQuotes?: boolean; demo?: boolean;
}) {
  const w = vaultText(useT());
  const mode = publicQuotes ? "public" : "practice";
  const usingSystem = managed || credential?.source === "system";
  const until = credential?.expires_at;
  const soon = until && credential.status === "ready" && until * 1000 - Date.now() <= 7 * 86400000;
  const wizard = ".\\.venv\\Scripts\\python.exe -m fd_paper_trading.paper_exchange.vault_cli --mode " + mode + " --owner " + owner;
  const start = ".\\scripts\\start-paper-exchange.ps1 -UseExchangeVault" + (publicQuotes ? " -PublicQuotes" : "");
  return <details className="keyring">
    <summary>
      <span><IconKey size={17} aria-hidden />{w("title")} · {w(usingSystem ? "system" : "environment")}</span>
      {credential && <strong className={credential.status === "ready" && !soon ? "up" : "gold"}>
        {w(credential.status)}{soon ? " · " + w("warning") : ""}
      </strong>}
      <span className="gold">{w("wizard")}</span>
    </summary>
    <div className="keyring-details">
      {credential && <div>
        <b>{w(demo ? "demo" : credential.trading_key ? "both" : "read")}</b>
        {!!until && <span> · {w("until")} {utc(until, true)} UTC</span>}
        <p>{w("local")}</p>
      </div>}
      {!publicQuotes && !demo && <p className="gold">{w("practice")}</p>}
      <p>{w("steps")}</p>
      <code dir="ltr">{wizard}</code>
      {!usingSystem && <><p>{w("start")}</p><code dir="ltr">{start}</code></>}
      {demo && <p>{w("enable")} <b>-EnableSandboxOrders</b></p>}
      <p className="gold">{w("caution")}</p>
      {!!credential?.events.length && <div>
        <b>{w("history")}</b>
        <ol>{credential.events.map(({ action, at }, i) => <li key={i}>
          <time dateTime={new Date(at * 1000).toISOString()}>{utc(at, true)} UTC</time> · {w(action)}
        </li>)}</ol>
      </div>}
    </div>
  </details>;
}
