#!/usr/bin/env bash
# Shared app-launcher check run on the exact candidate installer by both install-test.yml and ship.yml.
# Proves the installed app is found by name in the OS app launcher (with its icon) and opens cleanly.
set -euxo pipefail

mkdir -p "$RUNNER_TEMP/proof"
started() { for _ in $(seq 1 60); do [ -s "$1" ] && return 0; sleep 2; done; return 1; }

case "$RUNNER_OS" in
Linux)
  app="$HOME/Applications/TakeoffPal-Linux-x86_64.AppImage"
  mkdir -p "$(dirname "$app")"
  cp "$RUNNER_TEMP/in/$INSTALLER" "$app"
  chmod 755 "$app"  # back where the launcher entry's Exec points
  entry="$HOME/.local/share/applications/takeoffpal.desktop"
  cat "$entry"
  grep -qx 'Name=Takeoff Pal' "$entry"
  grep -qx 'Icon=takeoffpal' "$entry"
  test -s "$HOME/.local/share/icons/hicolor/scalable/apps/takeoffpal.svg"
  sudo apt-get install -y -qq libglib2.0-bin x11-utils > /dev/null
  export DISPLAY=:99
  if ! xdpyinfo -display :99 >/dev/null 2>&1; then
    Xvfb :99 -screen 0 1920x1080x24 &
    sleep 2
  fi
  shown() { xdotool search --onlyvisible --name 'Takeoff Pal' getwindowname %@ | LC_ALL=C grep -x 'Takeoff Pal[^ -~]*'; }
  if shown; then echo "::error::a Takeoff Pal window is left from the step above"; exit 1; fi
  gio launch "$entry"
  for _ in $(seq 1 90); do shown && break; sleep 2; done
  shown  # opened from its launcher entry: its own window shows
  pkill -f TakeoffPal || true
  cp "$entry" "$RUNNER_TEMP/proof/launcher-entry.txt"
  ;;
macOS)
  hdiutil attach -nobrowse -readonly -mountpoint "$RUNNER_TEMP/m" "$RUNNER_TEMP/in/$INSTALLER"
  app=$(find "$RUNNER_TEMP/m" -maxdepth 1 -name '*.app' | head -n 1)
  ditto "$app" "/Applications/$(basename "$app")"
  hdiutil detach "$RUNNER_TEMP/m"
  app="/Applications/$(basename "$app")"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app"
  found=$(osascript -l JavaScript -e 'ObjC.import("AppKit"); $.NSWorkspace.sharedWorkspace.fullPathForApplication("Takeoff Pal").js')
  test "$found" = "$app"
  icon=$(/usr/libexec/PlistBuddy -c 'Print CFBundleIconFile' "$app/Contents/Info.plist")
  test -s "$app/Contents/Resources/${icon%.icns}.icns"
  open -a "Takeoff Pal" --args --no-browser --port 0 --session-file "$RUNNER_TEMP/opened.json"
  started "$RUNNER_TEMP/opened.json"
  pkill -f "$app" || true
  echo "$found" > "$RUNNER_TEMP/proof/launcher-entry.txt"
  ;;
Windows)
  # shellcheck disable=SC2016 # PowerShell variables inside bash single quotes are intentional
  pwsh -NoProfile -Command '
    $ErrorActionPreference = "Stop"
    $links = @((Join-Path ([Environment]::GetFolderPath("Programs")) "Takeoff Pal.lnk"), (Join-Path ([Environment]::GetFolderPath("DesktopDirectory")) "Takeoff Pal.lnk"))
    foreach ($link in $links) { if (-not (Test-Path $link)) { throw "missing $link" } }
    $root = Join-Path $env:LOCALAPPDATA "Programs\Estimator\versions"
    Start-Process $links[0]
    $app = $null; foreach ($i in 1..60) { $app = Get-Process pythonw -EA SilentlyContinue | Where-Object { $_.Path -like "$root*" }; if ($app) { break }; Start-Sleep 2 }
    if (-not $app) { throw "the Start menu shortcut did not open Takeoff Pal" }
    $links | Out-File (Join-Path $env:RUNNER_TEMP "proof\launcher-entry.txt"); $app | Stop-Process -Force'
  ;;
*)
  echo "::error::Unsupported RUNNER_OS: $RUNNER_OS"
  exit 1
  ;;
esac

echo "PASS: found by name in the app launcher and opens"
