import { useEffect, useRef, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  IconArrowUpRight, IconChartCandle, IconChartPie, IconHistory, IconLock, IconPlus,
  IconSend, IconSparkles, IconTimeline, IconTrash, IconZoomCheck, IconListSearch,
  IconAlertTriangle, IconReportAnalytics, IconRoute, IconX,
} from "@tabler/icons-react";
import { api } from "../api/client";
import { AssistantAnswer } from "./AssistantAnswer";
import { InsightTools, FocusLabel } from "./AssistantInsights";
import { selectedRecord, selection, type Answer, type Focus, type Turn } from "./assistantEvidence";
import { words } from "./assistantText";
import { useExchange } from "./data";
import { pairName, utc } from "./format";
import { localError, useT } from "./language";
import { AssetIcon } from "./ui";
import { Protected } from "./Wallet";
import type { Template } from "./types";
import { templateName } from "./strategyLabels";
import { useStrategyCatalog } from "./useStrategyCatalog";
import "./assistant.css";

const starters = [
  ["market", "marketPrompt", IconChartCandle],
  ["portfolio", "portfolioPrompt", IconChartPie],
  ["review", "reviewPrompt", IconZoomCheck],
  ["explain", "explainPrompt", IconRoute],
  ["orders", "ordersPrompt", IconListSearch],
  ["anomalies", "anomaliesPrompt", IconAlertTriangle],
  ["report", "reportPrompt", IconReportAnalytics],
  ["strategy", "strategyPrompt", IconTimeline],
] as const;

const examples: Record<Template, string> = {
  sma_cross: "SMA 5/20", macd_cross: "MACD 12/26/9", rsi_reversion: "RSI 14/30/70",
  bollinger_breakout: "Bollinger 20/2", dca: "DCA 6",
};

function Workspace({ owner }: { owner: string }) {
  const t = useT(), w = words(t);
  const { snapshot } = useExchange();
  const markets = snapshot?.markets ?? [];
  const [params] = useSearchParams();
  const [selected, select] = useState(params.get("symbol") ?? "BTCUSDT");
  const market = markets.find(m => m.symbol === selected) ?? markets.find(m => m.symbol === "BTCUSDT");
  const symbol = market?.symbol ?? "BTCUSDT";
  const location = useLocation();
  const [focus, setFocus] = useState(() => selectedRecord(location.state, owner));
  const [question, setQuestion] = useState(() => focus ? w(focus.kind === "order" ? "orderPrompt" : "explainPrompt") : "");
  const [history, setHistory] = useState<Turn[]>([]);
  const [current, setCurrent] = useState<Turn>();
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [model, setModel] = useState(false);
  const request = useRef<AbortController>();
  const entry = useRef<HTMLTextAreaElement>(null);
  const output = useRef<HTMLDivElement>(null);
  const catalog = useStrategyCatalog(owner);
  const capabilities = useQuery({
    queryKey: ["exchange", "portfolio", "assistant", owner], gcTime: 0, staleTime: Infinity, retry: false,
    queryFn: async ({ signal }) => (await api.get<{ model_available: boolean }>("/exchange/assistant", { signal })).data,
  });
  const useModel = !!capabilities.data?.model_available && model;
  useEffect(() => () => { request.current?.abort(); }, []);

  function show(turn: Turn) {
    setCurrent(turn);
    setQuestion("");
    setFocus(undefined);
    setError(undefined);
    requestAnimationFrame(() => output.current?.scrollIntoView({ block: "nearest" }));
  }

  // A question belongs to the mounted account. Do not put it in a query key,
  // navigation state, the URL, persistent storage, or a shared chat history.
  async function ask(input: string, ticker = symbol, target?: Focus) {
    const text = input.trim();
    if (!text || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError(undefined);
    setQuestion(text);
    setFocus(target);
    select(ticker);
    try {
      const { data } = await api.post<Answer>("/exchange/assistant", {
        question: text, symbol: ticker, use_model: useModel,
        ...selection(target),
      }, { signal: controller.signal, timeout: 30000 });
      if (controller.signal.aborted) return;
      const wrongPair = target?.kind === "pair" && data.records?.length &&
        (data.intent !== "compare" || data.records.length !== 2 ||
          data.records.some((row, i) => row.kind !== "strategy" || row.reference !== target.ids[i]));
      if (data.owner_id !== owner || wrongPair) {
        setError("owner");
        return;
      }
      const turn = { question: text, symbol: ticker, answer: data, focus: target };
      setHistory(prev => [turn, ...prev.slice(0, 7)]);
      show(turn);
    } catch (e) {
      if (!controller.signal.aborted) setError(e);
    } finally {
      if (request.current === controller) {
        request.current = undefined;
        setBusy(false);
      }
    }
  }

  function prepare(turn?: Turn) {
    setQuestion(turn?.question ?? "");
    setFocus(turn?.focus);
    if (turn) select(turn.symbol);
    setCurrent(undefined);
    setError(undefined);
    entry.current?.focus();
  }

  return <div className="assistant-page">
    <header className="ai-title">
      <h1><IconSparkles size={27} />{w("AI")}</h1>
      <small><IconLock size={15} />{w("scope")}</small>
    </header>
    <div className="ai-layout">
      <div>
        <form className="ai-compose" onSubmit={event => { event.preventDefault(); void ask(question, symbol, focus); }}>
          {focus && <div className="ai-selected">
            <FocusLabel target={focus} />
            <button type="button" disabled={busy} aria-label={w("clearTarget")} onClick={() => prepare()}><IconX size={17} /></button>
          </div>}
          <textarea aria-label={w("question")} rows={3} maxLength={500} ref={entry} disabled={busy}
            value={question} placeholder={w("example")} onChange={e => setQuestion(e.target.value)}
            onKeyDown={e => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void ask(question, symbol, focus);
              }
            }} />
          <div className="ai-controls">
            <label title={w("tickerHint")}>{market && <AssetIcon market={market} size={19} />}
              <select value={symbol} disabled={busy || !!focus} aria-label={w("ticker")} onChange={e => select(e.target.value)}>
                {markets.map(m => <option key={m.symbol} value={m.symbol}>{pairName(m)}</option>)}
              </select>
            </label>
            <small>{question.length}/500</small>
            <button className="primary" type="submit" disabled={busy || !question.trim()}>
              {w("ask")}<IconSend size={16} /></button>
          </div>
          {capabilities.data?.model_available && <div className="ai-model">
            <label><input type="checkbox" disabled={busy} checked={model} onChange={e => setModel(e.target.checked)} />
              {w("consent")}</label>{model && <p>{w("consentHint")}</p>}
          </div>}
        </form>
        {!focus && <InsightTools busy={busy} ask={(prompt, pair) => void ask(prompt, symbol, pair)} />}
        <div className="ai-output" ref={output} aria-live="polite">
          {busy ? <p role="status">{w("busy")}</p> : error ? <p role="alert">{error === "owner" ? w("check") : localError(error, t)}</p>
            : current ? <AssistantAnswer turn={current} owner={owner} edit={() => prepare(current)}
              repeat={() => void ask(current.question, current.symbol, current.focus)} />
              : !focus && <section className="ai-suggestions">
                <h2>{w("intro")}</h2>
                <div>{starters.map(([intent, key, Icon]) => <button key={intent} onClick={() => void ask(w(key))}>
                  <Icon size={21} /><strong>{w(intent)}</strong><IconArrowUpRight size={17} />
                  <span>{w(key)}</span></button>)}</div>
              </section>}
        </div>
      </div>
      <aside>
        {history.length > 0 && <section className="ai-history">
          <header><h2><IconHistory size={18} />{w("history")}</h2>
            <button disabled={busy} onClick={() => prepare()}><IconPlus size={16} />{w("new")}</button></header>
          {history.map((turn, i) => <button key={i} type="button" disabled={busy} aria-pressed={turn === current}
            onClick={() => show(turn)}><span>{turn.question}</span>
            <small>{w(turn.answer.intent)} · {utc(turn.answer.at)} UTC</small></button>)}
          <button disabled={busy} className="ai-clear" onClick={() => { setHistory([]); prepare(); }}>
            <IconTrash size={15} />{w("reset")}</button>
        </section>}
        {!focus && !!catalog.data?.templates.length && <section className="ai-templates">
          <h2>{w("examples")}</h2>
          {catalog.data.templates.map(({ id }) => <button key={id} disabled={busy} onClick={() => {
            setQuestion(w("templatePrompt").replace("{template}", examples[id]));
            entry.current?.focus();
          }}><span>{templateName(id, t)}</span><IconPlus size={15} /></button>)}
        </section>}
        <section className="ai-scope">
          <h2><IconLock size={17} />{useModel ? w("ollama") : w("local")}</h2>
          <p>{w("limits")}</p><p>{w("tickerHint")} {w("ordersHint")}</p><p>{w("privacy")}</p>
        </section>
      </aside>
    </div>
  </div>;
}

export default function Assistant() {
  return <Protected>{wallet => <Workspace key={wallet.user.id + "/" + wallet.reset_at} owner={wallet.user.id} />}</Protected>;
}
