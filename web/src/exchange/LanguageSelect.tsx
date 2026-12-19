import { htmlLang, isLanguage, languages, useLanguage, type Language } from "./language";

export function LanguageSelect({ label = "Language", className }: { label?: string; className?: string }) {
  const { lang, set } = useLanguage();
  return <select aria-label={label} className={className} value={lang} onChange={e => {
    if (isLanguage(e.target.value)) set(e.target.value);
  }}>
    {(Object.keys(languages) as Language[]).map(key =>
      <option key={key} value={key} lang={htmlLang(key)}>{languages[key]}</option>)}
  </select>;
}
