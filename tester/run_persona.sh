#!/usr/bin/env bash
# Runs inside the emulator: sets the phone up like the persona's, installs the
# APK and starts the agent. Needs env: PERSONA FONT_SCALE THEME LOCALE LAT LNG MAX_STEPS
set -uo pipefail
adb wait-for-device
for i in $(seq 1 60); do [ "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1 ] && break; sleep 3; done
mkdir -p "results/$PERSONA"

# Phone language (the emulator boots in en-US; google_apis images allow adb root)
if [ "$(adb shell getprop persist.sys.locale | tr -d '\r')" != "$LOCALE" ]; then
  adb root >/dev/null 2>&1; sleep 3; adb wait-for-device
  adb shell "setprop persist.sys.locale $LOCALE; setprop ctl.restart zygote"; sleep 10; adb wait-for-device
  for i in $(seq 1 60); do [ "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1 ] && break; sleep 3; done
fi

# The package name is read from the APK itself
AAPT2=$(ls "${ANDROID_HOME:-/usr/local/lib/android/sdk}"/build-tools/*/aapt2 2>/dev/null | sort -V | tail -1)
PKG=$("$AAPT2" dump packagename app.apk 2>/dev/null | tr -d '\r')
case "$PKG" in ""|*[!A-Za-z0-9._]*) echo "could not read a valid package name from the APK"; exit 1 ;; esac
echo "$PKG" > "results/$PERSONA/package.txt"

adb install -r -g app.apk || adb install -r app.apk || { echo "install failed"; echo "install failed" > "results/$PERSONA/INSTALL_FAILED.txt"; exit 0; }
adb shell settings put system font_scale "${FONT_SCALE:-1.0}"
[ "${THEME:-light}" = dark ] && adb shell cmd uimode night yes
adb emu geo fix "${LNG:-0}" "${LAT:-0}" >/dev/null 2>&1 || true
adb shell settings put global window_animation_scale 0
adb shell settings put global transition_animation_scale 0
adb shell settings put global animator_duration_scale 0

python3 tester/agent.py --persona "$PERSONA" --package "$PKG" --out "results/$PERSONA" --max-steps "${MAX_STEPS:-60}" \
  2> "results/$PERSONA/agent-log.txt"
echo "agent exit: $?"
tail -n 5 "results/$PERSONA/agent-log.txt" || true
