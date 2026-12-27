import type { Translate } from "./language";
import { automationText } from "./locales/automation";
import { diagnosticText } from "./locales/diagnostics";
import { orderText } from "./locales/orderCenter";
import { isVenueError, liveText } from "./locales/venues";

function riskLabel(reason: string, t: Translate) {
  const a = automationText(t);
  switch (reason) {
    case "daily": case "gross": case "pending": case "auto": return a(`max_${reason}`);
    case "order_count": return a("max_orders");
    case "drawdown": return a("max_drawdown_pct");
    case "circuit": return a("trip");
    case "membership": case "uncertain": case "stale": case "no_accounts":
    case "recovery": case "unpriced": case "margin": return a(reason);
    default: return diagnosticText(t)("unknown");
  }
}

// Historical blocks can refer to a stale signal or insufficient plan
// inventory even when the current account snapshot is valid.
function reasonLabel(code: string, t: Translate) {
  const w = diagnosticText(t);
  switch (code) {
    case "missing_fills": case "opening_unitemized": case "pending_amend": case "statement_mismatch":
    case "stale": case "disabled": case "limit": case "no_evidence": case "inventory": return w(code);
    case "not_sent": return orderText(t)("not_sent");
    default: {
      const key = "venue_" + code;
      return isVenueError(key) ? liveText(t)(key) : w("unknown");
    }
  }
}

export function executionReason(code: string, risks: string[] = [], t: Translate) {
  return [...new Set([reasonLabel(code, t), ...risks.map(reason => riskLabel(reason, t))])].join(" · ");
}
