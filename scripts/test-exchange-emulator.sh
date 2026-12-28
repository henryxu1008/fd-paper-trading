#!/usr/bin/env bash
# Replay the CI boot sequence without starting an emulator or calling Gradle.
set -euo pipefail
adb() {
    local component=com.android.launcher3/.Launcher
    if (( ${attempt:-1} <= 4 )); then component=com.android.settings/.FallbackHome; fi
    case "$*" in
        *resolve-activity*) echo "$component" ;;
        *dumpsys*)
            # The real launcher briefly loses focus after taking over.
            if (( attempt == 7 )); then component=com.android.systemui/.Panel; fi
            echo "mCurrentFocus=Window{abc u0 $component}" ;;
        *keyevent*|*logcat*) return 0 ;;
        *) return 2 ;;
    esac
}
sleep() { :; }
gradle() { echo "Test launch on probe $attempt"; }
result=$(
    export GITHUB_ACTIONS=true
    source scripts/check-exchange-emulator.sh
)
echo "$result"
# Four placeholder frames, two real frames, one interruption, three stable frames.
grep -Fxq 'Test launch on probe 10' <<<"$result"
