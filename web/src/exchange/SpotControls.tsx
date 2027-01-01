import { useT } from "./language";
import { modeFor, type ExecutionDraft, type Policy } from "./spotExecution";

export function SpotControls({ draft, change, limit, base }: {
  draft: ExecutionDraft; change: (next: ExecutionDraft) => void; limit: boolean; base: string;
}) {
  const t = useT();
  const mode = modeFor(draft, limit);
  const canQueue = mode === "GTC" || mode === "post_only";
  return <>
    <label className="form-row spot-execution">
      <span>{t("执行方式", "Execution")}</span>
      <select value={mode} onChange={e => {
        const next = e.target.value as Policy;
        change({ ...draft, mode: next, queue: draft.queue && (next === "GTC" || next === "post_only") });
      }}>
        {limit && <option value="GTC">{t("GTC · 持续有效", "GTC · Until cancelled")}</option>}
        <option value="IOC">{t("IOC · 立即成交或取消", "IOC · Immediate or cancel")}</option>
        <option value="FOK">{t("FOK · 全部成交或取消", "FOK · Fill or kill")}</option>
        {limit && <>
          <option value="post_only">{t("Post Only · 只挂单", "Post Only")}</option>
          <option value="iceberg">{t("冰山委托", "Iceberg")}</option>
          <option value="twap">{t("TWAP · 分时委托", "TWAP · Timed slices")}</option>
        </>}
      </select>
    </label>
    {canQueue && <label className="risk-check">
      <input type="checkbox" checked={draft.queue} onChange={e => change({ ...draft, queue: e.target.checked })} />
      {t("估算盘口排队", "Simulate queue priority")}
    </label>}
    {mode === "iceberg" && <label className="input-row">
      <span>{t("每笔展示量", "Display size")}</span>
      <input inputMode="decimal" maxLength={16} value={draft.display} onChange={e => change({ ...draft, display: e.target.value.trim() })} />
      <span>{base}</span>
    </label>}
    {mode === "twap" && <>
      <label className="input-row">
        <span>{t("拆分笔数", "Slices")}</span>
        <input inputMode="numeric" maxLength={3} placeholder="2 – 100" value={draft.slices}
          onChange={e => change({ ...draft, slices: e.target.value.trim() })} />
      </label>
      <label className="input-row">
        <span>{t("释放间隔", "Release interval")}</span>
        <input inputMode="numeric" maxLength={4} placeholder="2 – 3600" value={draft.interval}
          onChange={e => change({ ...draft, interval: e.target.value.trim() })} />
        <span>{t("秒", "sec")}</span>
      </label>
    </>}
  </>;
}

export function SpotHint({ draft, limit }: { draft: ExecutionDraft; limit: boolean }) {
  const t = useT();
  const mode = modeFor(draft, limit);
  if (mode === "FOK") return <>{t("按委托数量一次全部成交，深度不足时整单拒绝。", "Fill the entire size immediately or reject the order.")}</>;
  if (mode === "IOC") return <>{t("立即按可用深度撮合，未成交部分自动取消。", "Match available depth now and cancel the remainder.")}</>;
  if (mode === "iceberg") return <>{t("每次报价最多成交一片。展示量耗尽后在下一次报价重新挂出，最多 100 片。", "At most one slice per quote. Replenish on the next quote after each fill completes. Up to 100 slices.")}</>;
  if (mode === "twap") return <>{t("首笔立即释放，后续在间隔到期后的首个有效报价释放。未成交量继续挂单，断流期间暂停。", "Release the first slice now, then one on the first valid quote at or after each interval. Unfilled size rests. Pauses on feed gaps.")}</>;
  return <>
    {mode === "post_only" ? t("若限价可立即成交，整单拒绝。", "Reject the order if it would fill immediately.") :
      t("未成交部分保留至撤单，并冻结资金或持仓。", "The remainder reserves cash or holdings until filled or cancelled.")}
    {draft.queue && " " + t("挂单时同价档的在先数量优先消耗可成交深度。", "Size already at that price consumes matching depth first.")}
  </>;
}
