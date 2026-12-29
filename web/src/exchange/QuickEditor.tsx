import { useRef, useState, type FormEvent } from "react";
import { isAxiosError } from "axios";
import { IconPlus, IconX } from "@tabler/icons-react";
import { Dialog } from "./Dialog";
import { pairName } from "./format";
import { useT } from "./language";
import type { Market } from "./types";
import { useSaveQuick, validBudgets, type QuickSettings } from "./quickSettings";

interface Props {
  current: QuickSettings;
  pairs: string[];
  markets: Market[];
  unavailable: boolean;
  close: () => void;
  refresh: () => void;
}

export function QuickEditor({ current, pairs, markets, unavailable, close, refresh }: Props) {
  const t = useT();
  const [draft, set] = useState(() => ({ ...current, symbols: pairs }));
  const save = useSaveQuick(current.owner);
  const sending = useRef(false);
  const changed = current.revision !== draft.revision;
  const conflict = changed || (isAxiosError(save.error) && save.error.response?.status === 409);
  const pending = save.isPending;
  const amounts = draft.amounts;
  const valid = validBudgets(amounts);
  const symbols = draft.symbols;
  const remaining = markets.filter(m => !symbols.includes(m.symbol));
  const disabled = conflict || unavailable || pending || !valid || !symbols.length;
  const reload = () => {
    if (!changed) { refresh(); return; }
    save.reset();
    set({ ...current, symbols: pairs });
  };
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (disabled || sending.current) return;
    sending.current = true;
    try {
      await save.mutateAsync(draft);
      close();
    } catch { /* Keep the draft and show the mutation error. */ }
    finally { sending.current = false; }
  }
  return <Dialog title={t("编辑快捷交易", "Edit quick trade")} close={close} busy={pending}>
    <form className="quick-editor" onSubmit={submit}>
      <p>{t("常用交易对和买入预算在同一账户的设备间同步。每笔订单仍需预览确认。", "Pinned pairs and buy budgets sync across your devices. Each order still needs review and confirmation.")}</p>
      <fieldset disabled={pending || conflict}>
        <legend>{t("常用交易对", "Pinned pairs")} · {symbols.length}/6</legend>
        <div className="quick-pins">{symbols.map((s, i) => {
          const market = markets.find(m => m.symbol === s);
          return <div key={s}>
            <button type="button" aria-pressed={i === 0}
              aria-label={t("设为默认", "Set default") + " " + s}
              onClick={() => set({ ...draft, symbols: [s, ...symbols.filter(p => p !== s)] })}>
              {market ? pairName(market) : s}
            </button>
            <button type="button" aria-label={t("移除", "Remove") + " " + s}
              onClick={() => set({ ...draft, symbols: symbols.filter(p => p !== s) })}><IconX size={16} /></button>
          </div>;
        })}</div>
        {symbols.length < 6 && remaining.length > 0 && <select aria-label={t("添加交易对", "Add pair")} value=""
          onChange={e => { if (e.target.value) set({ ...draft, symbols: [...symbols, e.target.value] }); }}>
          <option value="">{t("添加交易对", "Add pair")}</option>
          {remaining.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
        </select>}
        <small>{t("点选交易对设为默认，下一次打开快捷交易时生效。", "Tap a pair to open it by default next time.")}</small>
      </fieldset>
      <fieldset disabled={pending || conflict}>
        <legend>{t("买入预算（含费）", "Buy budgets incl. fees")} · USDT</legend>
        <div className="quick-fields">{amounts.map((value, i) => <label key={i}>
          <input aria-label={t("预算", "Budget") + " " + (i + 1)} inputMode="decimal" autoComplete="off"
            value={value} maxLength={12} onChange={e => set({ ...draft,
              amounts: amounts.map((v, index) => index === i ? e.target.value.trim() : v) })} />
          <button type="button" disabled={amounts.length === 1} aria-label={t("移除预算", "Remove budget") + " " + (i + 1)}
            onClick={() => set({ ...draft, amounts: amounts.filter((_, index) => index !== i) })}><IconX size={16} /></button>
        </label>)}
        {amounts.length < 4 && <button type="button" className="outline"
          onClick={() => set({ ...draft, amounts: [...amounts, ""] })}>
          <IconPlus size={16} />{t("添加预算", "Add budget")}</button>}</div>
        <small className={valid ? undefined : "down"}>{t("设置 1 至 4 个不同金额，每个至少 2 USDT，最多两位小数。", "Set 1–4 different amounts, at least 2 USDT each, with up to two decimals.")}</small>
      </fieldset>
      {conflict ? <div role="alert">
        {t("其他设备已更新设置，请载入最新版本后再编辑。", "Settings changed on another device. Load the latest version to edit.")}
        <button type="button" className="gold" disabled={pending} onClick={reload}>{t("载入最新设置", "Load latest settings")}</button>
      </div> : (save.isError || unavailable) && <div role="alert">
        {t("无法确认设置，请联网核对后再保存。", "Settings unconfirmed. Check them online before saving again.")}
        <button type="button" className="gold" onClick={refresh}>{t("刷新", "Refresh")}</button>
      </div>}
      <button type="submit" className="primary" disabled={disabled}>{t("保存快捷设置", "Save shortcuts")}</button>
    </form>
  </Dialog>;
}
