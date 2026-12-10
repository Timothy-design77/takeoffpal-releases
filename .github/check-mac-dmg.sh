#!/usr/bin/env bash
# check-mac-dmg.sh <dmg>: a signed Mac DMG is fit to ship. Run by sign-and-notarize-mac.sh after stapling and by
# ship.yml on the draft's DMG. Passes only when the DMG is stapled, its signature and the app's inside it verify, both
# are signed by exactly "Developer ID Application: <signer> (<apple_team_id>)" from signing-policy.json, Gatekeeper
# accepts both as notarized Developer ID code, and the app's bundle still matches its build-manifest.json (what
# Estimator's release gate checks). APPLE_POLICY names another policy file (tests only).
set -euo pipefail
dmg=$1
here="$(cd "$(dirname "$0")" && pwd)"
policy() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' \
  "${APPLE_POLICY:-$here/signing-policy.json}" "$1"; }
signer="$(policy signer)" team="$(policy apple_team_id)"
[[ -n "$signer" && $team =~ ^[A-Z0-9]{10}$ ]] \
  || { echo "::error::signing-policy.json needs the signer and its 10-character apple_team_id to check a signed DMG"; exit 1; }
want="Developer ID Application: $signer ($team)"

authority() {  # the leaf signer: the first Authority= line
  local leaf
  leaf="$(codesign -dvv "$1" 2>&1 | grep -m1 '^Authority=' || true)"
  [ "$leaf" = "Authority=$want" ] || { echo "::error::$1 is not signed by $want (${leaf:-no signature})"; exit 1; }
}
gatekeeper() {  # Gatekeeper must accept it as notarized Developer ID code, not just signed code.
  local out status=0
  out="$(spctl -a -vvv "$@" 2>&1)" || status=$?
  echo "$out"
  [[ $status == 0 && "$out" == *"source=Notarized Developer ID"* ]] || { echo "::error::Gatekeeper rejects $*"; exit 1; }
}

xcrun stapler validate "$dmg"
codesign --verify --strict --verbose=2 "$dmg"
authority "$dmg"
gatekeeper -t open --context context:primary-signature "$dmg"
mount="$(mktemp -d "${RUNNER_TEMP:-/tmp}/dmg.XXXXXX")"
hdiutil attach -nobrowse -readonly -mountpoint "$mount" "$dmg" > /dev/null
trap 'hdiutil detach "$mount" > /dev/null 2>&1 || hdiutil detach -force "$mount" > /dev/null 2>&1 || true' EXIT
apps=("$mount"/*.app)  # the one app the DMG holds, whatever its name ("Takeoff Pal.app" today)
[[ ${#apps[@]} == 1 && -d ${apps[0]} ]] || { echo "::error::The DMG must hold exactly one .app, not: ${apps[*]}"; exit 1; }
app="${apps[0]}"
codesign --verify --deep --strict --verbose=2 "$app"
authority "$app"
gatekeeper -t exec "$app"
python3 -I "$here/mac-manifest.py" check "$app/Contents/Resources/bundle"
echo "DMG and app: $want, notarized and stapled"
