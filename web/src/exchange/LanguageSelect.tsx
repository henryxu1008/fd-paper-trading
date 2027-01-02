import { useSyncExternalStore } from "react";
import { htmlLang, isLanguage, languages, useLanguage, type Language } from "./language";

const compact = window.matchMedia?.("(max-width: 515px)");
function listen(change: () => void) {
  compact?.addEventListener("change", change);
  return () => compact?.removeEventListener("change", change);
}

export function LanguageSelect({ label = "Language", className }: { label?: string; className?: string }) {
  const narrow = useSyncExternalStore(listen, () => compact?.matches ?? false);
  const { lang, set } = useLanguage();
  return <select aria-label={label} className={className} value={lang} onChange={e => {
    if (isLanguage(e.target.value)) set(e.target.value);
  }}>
    {(Object.keys(languages) as Language[]).map(key =>
      <option key={key} value={key} lang={htmlLang(key)}>{narrow && key === "pt-BR" ? "PT-BR" : languages[key]}</option>)}
  </select>;
}
