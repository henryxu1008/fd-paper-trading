#!/usr/bin/env bash
# Run only on the disposable AVD created by the Android CI job.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true ]] || exit 2
device=(adb -s emulator-5554)

diagnose() {
    # Only window and lifecycle events from this synthetic emulator.
    "${device[@]}" shell dumpsys window | grep -E 'mCurrentFocus=|mFocusedApp=' || true
    "${device[@]}" logcat -d -b events -s input_focus am_anr wm_resume_activity wm_pause_activity | tail -40 || true
}
trap 'if [[ $? != 0 ]]; then diagnose; fi' EXIT

# sys.boot_completed can precede a usable foreground window. Leave all
# permissions, lock protections, app dialogs and instrumentation timeouts intact.
home=$("${device[@]}" shell cmd package resolve-activity --brief -a android.intent.action.MAIN \
    -c android.intent.category.HOME | tr -d '\r' | tail -1)
[[ "$home" == */* && -n "${home%%/*}" ]]
"${device[@]}" shell input keyevent KEYCODE_WAKEUP
"${device[@]}" shell input keyevent KEYCODE_HOME
stable=0
for attempt in {1..60}; do
    focus=$("${device[@]}" shell dumpsys window | grep -F 'mCurrentFocus=' || true)
    if [[ "$focus" == *" ${home%%/*}/"* ]]; then
        stable=$((stable + 1))
        if (( stable >= 3 )); then break; fi
    else
        stable=0
    fi
    sleep 1
done
if (( stable < 3 )); then
    echo "Android launcher did not acquire stable focus" >&2
    exit 1
fi
echo "Android launcher focused on probe $attempt"
gradle -p mobile/android --no-daemon :app:connectedDebugAndroidTest
