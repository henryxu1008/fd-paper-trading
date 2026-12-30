import { useLayoutEffect, useRef, useState } from "react";
import { useT } from "./language";
import { trialText } from "./locales/trial";

export function TrialCode({ invite = false, disabled, prefill }: { invite?: boolean; disabled: boolean; prefill?: string }) {
  const w = trialText(useT());
  const field = useRef<HTMLInputElement>(null);
  const [filled, setFilled] = useState(false);
  useLayoutEffect(() => {
    if (field.current && invite && prefill) {
      field.current.value = prefill;
      setFilled(true);
    }
  }, [invite, prefill]);
  return <>
    <label>{w(invite ? "invitation" : "resetCode")}
      <input ref={field} type="password" name="code" required autoComplete="one-time-code" disabled={disabled}
        pattern="[a-fA-F0-9]{32}" placeholder={w("format")} title={w("format")}
        onInput={event => { setFilled(false); event.currentTarget.value = event.currentTarget.value.trim(); }} />
    </label>
    {filled && <small role="status">{w("fromLink")}</small>}
  </>;
}
