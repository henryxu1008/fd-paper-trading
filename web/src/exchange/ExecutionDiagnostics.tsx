import { IconActivity, IconChevronDown } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import type { ReactNode } from "react";
import { utc } from "./format";
import { useT } from "./language";
import { diagnosticText } from "./locales/diagnostics";
import "./diagnostics.css";

export function ExecutionDiagnostics({ headline, children }: {
  headline?: ReactNode; children: ReactNode;
}) {
  const w = diagnosticText(useT());
  return <details className="execution-diagnostics">
    <summary>
      <IconActivity size={17} aria-hidden />
      <b>{w("diagnostics")}</b>
      <IconChevronDown size={17} aria-hidden />
      {headline && <span>{headline}</span>}
    </summary>
    <div className="execution-evidence">{children}</div>
  </details>;
}

export function EvidenceTime({ at }: { at: number }) {
  return <time dateTime={new Date(at * 1000).toISOString()}>{utc(at, true)} UTC</time>;
}

export function SourceOrder({ reference, children }: { reference: string; children: ReactNode }) {
  // Only a simulated fill has a paper order. A plan lifecycle entry or a
  // shadow observation does not. An ID alone cannot select an external venue.
  if (!/^copy-[1-9]\d{0,18}$/.test(reference)) return null;
  return <Link to={"/order-center?environment=paper&q=" + reference}>{children} · {reference} →</Link>;
}
