import { useState } from "react";

// Both the trading terminal and the classic desktop/mobile clients use the
// same login API. An incomplete sign-in never creates a session.
export function useLoginFactor() {
  const [required, setRequired] = useState(false);
  const [value, setValue] = useState("");
  function requested(error: unknown) {
    const body = (error as { response?: { data?: { error?: { code?: string } } } })?.response?.data;
    if (body?.error?.code !== "factor_required") return false;
    setRequired(true);
    return true;
  }
  function reset() {
    setRequired(false);
    setValue("");
  }
  function fields() {
    if (!required) return {};
    setValue("");
    return { factor: value.trim() };
  }
  return { required, requested, reset, fields, value, setValue };
}

export function FactorInput({ label, factor }: {
  label: string; factor: ReturnType<typeof useLoginFactor>;
}) {
  if (!factor.required) return null;
  return <label className="col">
    <span className="muted">{label}</span>
    <input type="password" name="factor" autoComplete="one-time-code" autoFocus required maxLength={64}
      spellCheck={false} autoCapitalize="none" value={factor.value} onChange={e => factor.setValue(e.target.value)} />
  </label>;
}
