import { useState } from "react";
import { IconFolderPlus, IconPencil } from "@tabler/icons-react";
import { Dialog } from "./Dialog";
import { useFavorites } from "./ui";
import { useT } from "./language";
import { pairName } from "./format";
import type { Market } from "./types";
import "./watch.css";

export function useWatchGroup() {
  const { groups, list } = useFavorites();
  const [name, select] = useState("");
  const group = groups.find(g => g.name === name);
  return { name: group?.name ?? "", select, symbols: group?.symbols ?? list };
}

export function WatchGroups({ markets, value, select }: {
  markets: Market[]; value: string; select: (name: string) => void;
}) {
  const t = useT();
  const { groups, saveGroup, removeGroup } = useFavorites();
  const [editing, setEditing] = useState<string>();
  const [name, setName] = useState("");
  const [symbols, setSymbols] = useState<string[]>([]);
  const [deleting, setDeleting] = useState(false);
  const add = t("新建分组", "New group");
  const edit = t("编辑分组", "Edit group");
  const duplicate = groups.some(g => g.name === name.trim() && g.name !== editing);
  function start(old: string) {
    setEditing(old);
    setName(old);
    setDeleting(false);
    setSymbols(groups.find(g => g.name === old)?.symbols ?? []);
  }
  const close = () => setEditing(undefined);
  return <div className="watch-groups">
    <select value={value} onChange={e => select(e.target.value)} aria-label={t("自选分组", "Watchlists")}>
      <option value="">{t("全部自选", "All favorites")}</option>
      {groups.map(g => <option key={g.name} value={g.name}>{g.name} ({g.symbols.length})</option>)}
    </select>
    {value && <button className="icon-button" aria-label={edit} title={edit} onClick={() => start(value)}><IconPencil size={17}/></button>}
    <button className="icon-button" aria-label={add} title={add} onClick={() => start("")}><IconFolderPlus size={18}/></button>
    {editing !== undefined && <Dialog title={editing ? edit : add} close={close}>
      <form className="watch-form" onSubmit={e => {
        e.preventDefault();
        if (duplicate || !name.trim()) return;
        saveGroup(name.trim(), symbols, editing);
        select(name.trim());
        close();
      }}>
        <label>{t("分组名称", "Group name")}<input required value={name} maxLength={24}
          onChange={e => setName(e.target.value)} /></label>
        {duplicate && <p role="alert" className="down">{t("分组名称已存在", "Group name already exists")}</p>}
        <div className="watch-checks">
          {markets.map(m => <label key={m.symbol}><input type="checkbox" checked={symbols.includes(m.symbol)}
            onChange={e => setSymbols(e.target.checked ? [...symbols, m.symbol] : symbols.filter(s => s !== m.symbol))} />
            {pairName(m)}</label>)}
        </div>
        <small>{t("勾选的交易对将加入自选。删除分组会保留自选。", "Checked pairs become favorites. Deleting a group keeps your favorites.")}</small>
        <div>
          {editing && <button type="button" className="outline" onClick={() => {
            if (!deleting) { setDeleting(true); return; }
            removeGroup(editing); select(""); close();
          }}>{deleting ? t("确认删除分组", "Confirm deletion") : t("删除分组", "Delete group")}</button>}
          <button disabled={!name.trim() || duplicate} className="primary">{t("保存分组", "Save group")}</button>
        </div>
      </form>
    </Dialog>}
  </div>;
}
