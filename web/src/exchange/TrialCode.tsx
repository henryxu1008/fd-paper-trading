import { useT } from "./language";
import { trialText } from "./locales/trial";

export function TrialCode({ invite = false, disabled }: { invite?: boolean; disabled: boolean }) {
  const w = trialText(useT());
  return <label>{w(invite ? "invitation" : "resetCode")}
    <input type="password" name="code" required autoComplete="one-time-code" disabled={disabled}
      pattern="[a-fA-F0-9]{32}" placeholder={w("format")} title={w("format")}
      onInput={event => { event.currentTarget.value = event.currentTarget.value.trim(); }} />
  </label>;
}
