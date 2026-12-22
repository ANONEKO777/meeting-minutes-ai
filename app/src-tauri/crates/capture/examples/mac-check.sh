#!/bin/sh
# Builds the check as an app of its own, so that macOS asks for permissions as it does for the real
# one, and shows its output here. mac-check.md says how to use it.
set -eu
crate=$(cd "$(dirname "$0")/.." && pwd)
target=${CARGO_TARGET_DIR:-$crate/target}
app="$target/錄音檢查.app"

cargo build --quiet --manifest-path "$crate/Cargo.toml" --target-dir "$target" --example mac_check
if ! cmp -s "$target/debug/examples/mac_check" "$target/mac_check.signed"; then
  rm -rf "$app"
  mkdir -p "$app/Contents/MacOS"
  cp "$target/debug/examples/mac_check" "$app/Contents/MacOS/mac_check"
  cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key><string>mac_check</string>
  <key>CFBundleIdentifier</key><string>local.meeting-minutes-ai.mac-check</string>
  <key>CFBundleName</key><string>錄音檢查</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>用來測試錄下你說的話。錄音只存在這台電腦。</string>
  <key>NSAudioCaptureUsageDescription</key><string>用來測試錄下其他人的聲音。錄音只存在這台電腦。</string>
</dict>
</plist>
PLIST
  codesign --force --sign - "$app"
  cp "$target/debug/examples/mac_check" "$target/mac_check.signed"
fi

output=$(mktemp)
open -W -n --stdout "$output" --stderr "$output" "$app" --args "$@" &
opened=$!
tail -f "$output" &
shown=$!
wait "$opened" || true
sleep 1
kill "$shown"
wait "$shown" 2>/dev/null || true
folder=$(sed -n 's/^錄音檔：//p' "$output")
rm -f "$output"
if [ -n "$folder" ]; then
  open "$folder"
fi
