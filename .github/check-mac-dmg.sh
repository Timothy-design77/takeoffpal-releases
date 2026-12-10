#!/usr/bin/env bash
# check-mac-dmg.sh <dmg> [identity]: a signed Mac DMG is fit to ship. Run by sign-and-notarize-mac.sh after stapling and
# by ship.yml on the draft's DMG. Passes only when the DMG is stapled, its signature and the app's inside it verify, both
# are signed by the same "Developer ID Application: <signing-policy.json signer> (<team>)" (exactly [identity] when
# given), Gatekeeper accepts both as notarized Developer ID code, and the app's bundle still matches its
# build-manifest.json (what Estimator's release gate checks).
set -euo pipefail
dmg=$1 want=${2:-}
here="$(cd "$(dirname "$0")" && pwd)"
signer="${APPLE_SIGNER_NAME:-$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["signer"])' \
  "$here/signing-policy.json")}"

authority() {  # the leaf signer: the first Authority= line
  local leaf
  leaf="$(codesign -dvv "$1" 2>&1 | grep -m1 '^Authority=' || true)"
  if [[ $leaf =~ ^Authority=(Developer\ ID\ Application:\ (.*)\ \([A-Z0-9]{10}\))$ ]] \
      && [ "${BASH_REMATCH[2]}" = "$signer" ] && { [ -z "$want" ] || [ "${BASH_REMATCH[1]}" = "$want" ]; }; then
    want="${BASH_REMATCH[1]}"
  else
    echo "::error::$1 is not signed by ${want:-Developer ID Application: $signer} (${leaf:-no signature})"
    exit 1
  fi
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
codesign --verify --deep --strict --verbose=2 "$mount/TakeoffPal.app"
authority "$mount/TakeoffPal.app"
gatekeeper -t exec "$mount/TakeoffPal.app"
python3 -I "$here/mac-manifest.py" check "$mount/TakeoffPal.app/Contents/Resources/bundle"
echo "DMG and app: $want, notarized and stapled"
