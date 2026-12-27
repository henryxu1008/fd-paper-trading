import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { IconChartDots, IconChevronDown, IconLine, IconList, IconMinus, IconTrash, IconArrowBackUp, IconX } from "@tabler/icons-react";
import { ChartGroup, Pane } from "./ChartPane";
import { maxDrawings, readDrawings, type Drawing, type Point, type Target } from "./chartDrawings";
import { PositionDialog } from "./Protection";
import { useT } from "./language";
import type { StudyLine } from "./indicators";
import type { OrderLine } from "./chartOrders";
import type { Detail, Market, OpenTrade, Protection } from "./types";
import { amount } from "./format";
import { workspaceText } from "./locales/workspace";
import type { PickChart } from "./ticketDraft";
import "./chartTools.css";

type Tool = Drawing["kind"] | Target | "order" | "stop";

export function DrawingPane({ market, detail, group, lines, mode, scope, choose, positions, draftRevision, annotations }: {
  market: Market; detail: Detail; group: ChartGroup; lines: StudyLine[]; mode: "area" | "candles";
  scope: string; choose?: PickChart; positions: OpenTrade[]; draftRevision?: number;
  annotations?: OrderLine[];
}) {
  const t = useT();
  const w = workspaceText(t);
  const [drawings, setDrawings] = useState(() => readDrawings(scope));
  const [tool, setTool] = useState<Tool>();
  const [start, setStart] = useState<Point>();
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<string>();
  const [editing, setEditing] = useState<{ id: string; suggested: Protection }>();
  const list = useRef<HTMLDetailsElement>(null);
  const position = positions.find(p => p.id === selected) ?? positions[0];
  const labels = {
    trend: t("趋势线", "Trend"), level: t("水平线", "Level"), fib: t("斐波那契回撤", "Fibonacci"),
    order: t("图上下单", "Chart order"), take_profit: t("止盈价", "Take profit"), stop_loss: t("止损价", "Stop loss"),
  };
  function reset() {
    setStart(undefined);
    setTool(undefined);
    setError("");
    if (list.current) list.current.open = false;
  }
  function select(next: Tool) {
    reset();
    if (tool !== next) setTool(next);
  }
  function save(next: Drawing[]) {
    setDrawings(next);
    reset();
    try {
      if (next.length) localStorage.setItem(scope, JSON.stringify(next));
      else localStorage.removeItem(scope);
    } catch { setError(t("本机存储不可用，刷新后画线将丢失。", "Storage unavailable. Drawings will be lost on reload.")); }
  }
  useEffect(() => {
    const update = (e: StorageEvent) => {
      if (e.key === scope || e.key === null) setDrawings(readDrawings(scope));
    };
    window.addEventListener("storage", update);
    return () => window.removeEventListener("storage", update);
  }, [scope]);
  useEffect(() => {
    function cancel(e: KeyboardEvent) {
      if (e.key === "Escape" && (tool || list.current?.open)) {
        e.preventDefault();
        reset();
      }
    }
    document.addEventListener("keydown", cancel, true);
    return () => document.removeEventListener("keydown", cancel, true);
  }, [tool]);
  useLayoutEffect(() => {
    // Disarm the picker on a new ticket or position without remounting the chart.
    reset();
  }, [position?.id, draftRevision]);
  const mayPick = !!choose;
  useLayoutEffect(() => {
    // A stale or busy ticket must not rearm a previous price pick on recovery.
    if (!mayPick && (tool === "order" || tool === "stop")) reset();
  }, [mayPick, tool]);

  function change(target: Target, price: number) {
    reset();
    if (position) setEditing({ id: position.id, suggested: { [target]: price.toFixed(market.precision) } });
  }
  function pick(point: Point) {
    if (!tool) return;
    if (tool === "order" || tool === "stop") {
      choose?.(point.price.toFixed(market.precision), tool === "stop" ? "stop" : "limit");
      reset();
    } else if (tool === "take_profit" || tool === "stop_loss") change(tool, point.price);
    else if (drawings.length >= maxDrawings) {
      setError(t("已达画线上限，请先删除旧画线。", "Drawing limit reached. Remove a drawing first."));
    } else if (tool === "level") save([...drawings, { kind: tool, start: point }]);
    else if (!start) setStart(point);
    else if (tool === "trend" && start.time === point.time) setError(t("请选择另一根 K 线。", "Select a different bar."));
    else if (tool === "fib" && start.price === point.price) setError(t("请选择另一个价格。", "Select a different price."));
    else save([...drawings, { kind: tool, start, end: point }]);
  }
  return <>
    <div className="sketch-tools" role="group" aria-label={t("画线工具", "Drawing tools")}>
      <button aria-pressed={tool === "trend"} onClick={() => select("trend")}><IconLine />{labels.trend}</button>
      <button aria-pressed={tool === "level"} onClick={() => select("level")}><IconMinus />{labels.level}</button>
      <button title={labels.fib} aria-label={labels.fib} aria-pressed={tool === "fib"}
        onClick={() => select("fib")}><IconList />Fib</button>
      <button disabled={!drawings.length && !tool} aria-label={t("撤销画线", "Undo drawing")} title={t("撤销画线", "Undo drawing")}
        onClick={() => tool ? reset() : save(drawings.slice(0, -1))}><IconArrowBackUp /></button>
      <details ref={list}>
        <summary aria-label={t("画线列表", "View drawings")}><IconChartDots /> {drawings.length}<IconChevronDown /></summary>
        <div className="drawing-list">
          <b>{market.symbol} · {detail.timeframe} · {drawings.length}/{maxDrawings}</b>
          {drawings.map((drawing, index) => <div key={index}>
            <span>{labels[drawing.kind]} · {amount(drawing.start.price)}
              {drawing.kind !== "level" && " → " + amount(drawing.end.price)}</span>
            <button aria-label={t("删除画线", "Delete drawing") + " " + (index + 1)}
              onClick={() => save(drawings.filter((_, i) => i !== index))}><IconTrash /></button>
          </div>)}
          <button disabled={!drawings.length} onClick={() => save([])}><IconTrash />{t("清空当前画线", "Clear these drawings")}</button>
        </div>
      </details>
      {choose && <button className="order-picker" aria-pressed={tool === "order"} onClick={() => select("order")}>{labels.order}</button>}
      {choose && <button aria-pressed={tool === "stop"} onClick={() => select("stop")}>{w("pick")}</button>}
    </div>
    {position && <div className="sketch-tools position-tools">
      <select aria-label={t("图表持仓", "Chart position")} value={position.id} onChange={e => setSelected(e.target.value)}>
        {positions.map(p => <option key={p.id} value={p.id}>
          {p.side === "LONG" ? t("多", "Long") : t("空", "Short")} · {amount(p.quantity)} {market.base} @ {amount(p.entry_price)} · {p.id.slice(0, 6)}
        </option>)}
      </select>
      {(["take_profit", "stop_loss"] as const).map(k => <button key={k} onClick={() => select(k)}
        aria-pressed={tool === k}>{labels[k]}</button>)}
    </div>}
    {(tool || error) && <div className="sketch-hint" role="status">
      {error || (tool === "order" ? t("点选价格填入限价，需在交易面板确认下单。", "Pick a limit price. Confirm the order in the ticket.") :
        tool === "stop" ? w("choose") :
        tool === "trend" || tool === "fib" ? (start ? t("点选终点", "Pick the endpoint") : t("点选起点", "Pick the starting point")) :
          t("点选图表上的价格", "Pick a price on the chart"))}
      <button aria-label={t("取消选取", "Cancel selection")} onClick={reset}><IconX size={16} /></button>
    </div>}
    <div className="primary-plot">
      <header><strong>{market.base}/{market.quote}</strong> {detail.timeframe}</header>
      <Pane mode={mode} candles={detail.candles} precision={market.precision} lines={lines} group={group} annotations={annotations}
        controls={{ drawings, start, pick: tool ? pick : undefined, position, change }} />
    </div>
    {editing && <PositionDialog initial="protect" id={editing.id} suggested={editing.suggested} close={() => setEditing(undefined)} />}
  </>;
}
