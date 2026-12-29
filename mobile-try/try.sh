#!/usr/bin/env bash
# Opens the built app on an emulator or iPhone simulator that is already running, goes through its tabs and keeps
# a picture of every screen:
#   PLATFORM=android OUT=<folder of build.sh> TABS='["Home"]' DEVICE=emulator-5554 try.sh
set -euo pipefail

: "${PLATFORM:?}" "${OUT:?}" "${TABS:?}" "${DEVICE:?}"
here=$(cd "$(dirname "$0")" && pwd)
app_id=$(cat "$OUT/app-id.txt")
screens="$OUT/screens"
mkdir -p "$screens"

finish() {
  if [ "$PLATFORM" = android ]; then
    adb -s "$DEVICE" exec-out screencap -p > "$screens/last.png" || true
    adb -s "$DEVICE" logcat -d -b crash > "$screens/crash.log" || true
  else
    xcrun simctl io "$DEVICE" screenshot "$screens/last.png" > /dev/null || true
  fi
}
trap finish EXIT

if [ "$PLATFORM" = android ]; then
  adb -s "$DEVICE" install -r "$OUT/app.apk"
else
  xcrun simctl install "$DEVICE" "$OUT/App.app"
fi
python3 "$here/matrix.py" flow "$app_id" "$TABS" > "$OUT/flow.yaml"
open_app() { "${MAESTRO:-maestro}" --device "$DEVICE" test --test-output-dir "$screens" "$OUT/flow.yaml"; }
if ! open_app; then
  # A cloud emulator can drop its connection for a moment. Only then try once more: a failure of the app stays one.
  grep -rqs --include=maestro.log 'device offline' "$screens" || exit 1
  echo "The emulator lost its connection, trying again"
  rm -rf "${screens:?}"/*
  for _ in $(seq 60); do
    [ "$(adb -s "$DEVICE" get-state 2> /dev/null)" != device ] || break
    sleep 2
  done
  sleep 10
  open_app
fi

# The last tab can crash after its tap was accepted: the app must still be running.
sleep 3
if [ "$PLATFORM" = android ]; then
  running=$(adb -s "$DEVICE" shell pidof "$app_id" || true)
else
  running=$(xcrun simctl spawn "$DEVICE" launchctl list | grep -F "UIKitApplication:$app_id" | grep -E '^[0-9]+' || true)
fi
[ -n "$running" ] || {
  echo "$app_id stopped" >&2
  exit 1
}
