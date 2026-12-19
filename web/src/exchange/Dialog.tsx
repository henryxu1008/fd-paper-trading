import { useEffect, useRef, type ReactNode } from "react";
import { IconX } from "@tabler/icons-react";
import { useT } from "./language";

export function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const t = useT();
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog className="help-dialog money-dialog" aria-label={title} ref={ref} onClose={close}>
    <div>
      <button className="dialog-close icon-button" aria-label={t("关闭", "Dismiss")} onClick={() => ref.current?.close()}>
        <IconX size={18} />
      </button>
      <h2>{title}</h2>
      {children}
    </div>
  </dialog>;
}
