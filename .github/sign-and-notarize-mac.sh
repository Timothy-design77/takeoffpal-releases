#!/usr/bin/env bash
# mac-dmg.yml: sign-and-notarize-mac.sh <folder holding TakeoffPal.app> <dmg to make>
# With all five APPLE_* secrets set, signs every Mach-O in the app and then the app with the Developer ID in
# signing-policy.json's signer name (TakeoffPal LLC), makes and signs the DMG, notarizes and staples it, and fails unless
# check-mac-dmg.sh (Ship's own Mac check) accepts the result. With none of them set, makes the same unsigned DMG as
# before. With only some of them set it fails, so a typo in one secret can never ship an unsigned DMG as if it were
# signed. Secret values are never printed; the keychain and key files live only in $RUNNER_TEMP/apple, deleted on exit.
set -euo pipefail
folder=$1 dmg=$2
app="$folder/TakeoffPal.app"
here="$(cd "$(dirname "$0")" && pwd)"
entitlements="$here/macos-entitlements.plist"
# The legal name the Developer ID must carry: signing-policy.json's "signer" (APPLE_SIGNER_NAME overrides it in tests).
signer="${APPLE_SIGNER_NAME:-$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["signer"])' \
  "$here/signing-policy.json")}"

make_dmg() {
  ln -s /Applications "$folder/Applications"
  hdiutil create -volname TakeoffPal -srcfolder "$folder" -ov -format UDZO "$dmg"
}

missing="" present=""
for name in APPLE_DEVELOPER_ID_P12 APPLE_DEVELOPER_ID_P12_PASSWORD APPLE_API_KEY APPLE_API_KEY_ID APPLE_API_ISSUER; do
  if [ -n "${!name:-}" ]; then present="$present $name"; else missing="$missing $name"; fi
done
if [ -z "$present" ]; then
  echo "::notice::The DMG is unsigned: no Apple signing secrets are set."
  make_dmg
  exit 0
fi
if [ -n "$missing" ]; then
  echo "::error::Some Apple signing secrets are set but these are not:$missing. Set all five or none."
  exit 1
fi

# A keychain only this run uses, under a password made here; the .p12 is deleted as soon as it is imported.
work="$RUNNER_TEMP/apple" keychain="$RUNNER_TEMP/apple/signing.keychain-db"
mkdir -m 700 "$work"
trap 'security delete-keychain "$keychain" > /dev/null 2>&1 || true; rm -rf "$work"' EXIT
(umask 077
  printf '%s' "$APPLE_DEVELOPER_ID_P12" | base64 --decode > "$work/developer-id.p12"
  printf '%s\n' "$APPLE_API_KEY" > "$work/api-key.p8")
keychain_password="$(openssl rand -hex 32)"
security create-keychain -p "$keychain_password" "$keychain"
security set-keychain-settings -lut 3600 "$keychain"
security unlock-keychain -p "$keychain_password" "$keychain"
security import "$work/developer-id.p12" -k "$keychain" -f pkcs12 -P "$APPLE_DEVELOPER_ID_P12_PASSWORD" -T /usr/bin/codesign \
  > /dev/null
rm "$work/developer-id.p12"
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$keychain_password" "$keychain" > /dev/null
security list-keychains -d user -s "$keychain"
# Only "Developer ID Application: <signer> (<team>)": a personal certificate or another name is refused.
identity="" want=""
while IFS= read -r row; do
  if [[ $row =~ ^\ *[0-9]+\)\ ([0-9A-F]{40})\ \"(Developer\ ID\ Application:\ (.*)\ \([A-Z0-9]{10}\))\"$ ]] \
      && [ "${BASH_REMATCH[3]}" = "$signer" ]; then
    identity="${BASH_REMATCH[1]}" want="${BASH_REMATCH[2]}"
    break
  fi
done <<< "$(security find-identity -v -p codesigning "$keychain")"
[ -n "$identity" ] || { echo "::error::APPLE_DEVELOPER_ID_P12 holds no valid Developer ID Application identity for $signer"; exit 1; }
echo "Signing as $want"

# Inside-out: every Mach-O in the app, deepest first, then the app (the launcher may be a shell script, not Mach-O).
# codesign rewrites each Mach-O it signs, and Estimator's release gate requires the bundle to match its
# build-manifest.json: check the pristine bundle, record what gets signed, refresh exactly those entries, then seal.
bundle="$app/Contents/Resources/bundle"
python3 -I "$here/mac-manifest.py" check "$bundle"
: > "$work/signed.txt"
sign() { codesign --force --timestamp --options runtime --sign "$identity" "$@"; }
find "$app/Contents" -type f | awk -F/ '{print NF "\t" $0}' | sort -rn | cut -f2- | while IFS= read -r file; do
  if [[ "$(file -b "$file")" == Mach-O* ]]; then
    sign --entitlements "$entitlements" "$file"
    printf '%s\n' "$file" >> "$work/signed.txt"
  fi
done
python3 -I "$here/mac-manifest.py" refresh "$bundle" "$work/signed.txt"
sign --entitlements "$entitlements" "$app"

make_dmg
codesign --force --timestamp --sign "$identity" "$dmg"

notary() { xcrun notarytool "$@" --key "$work/api-key.p8" --key-id "$APPLE_API_KEY_ID" --issuer "$APPLE_API_ISSUER"; }
notary submit "$dmg" --wait --timeout 40m --output-format plist > "$work/notary.plist" || true
status="$(plutil -extract status raw -o - "$work/notary.plist" 2> /dev/null || true)"
id="$(plutil -extract id raw -o - "$work/notary.plist" 2> /dev/null || true)"
echo "Notary submission ${id:-(none)}: ${status:-no answer}"
if [ "$status" != Accepted ]; then
  [ -z "$id" ] || notary log "$id" || true
  echo "::error::The notary service did not accept the DMG (${status:-no answer})"
  exit 1
fi
xcrun stapler staple "$dmg"

# Check what ships exactly as Ship will: the stapled DMG, and the app as it comes out of it, both $want.
APPLE_SIGNER_NAME="$signer" bash "$here/check-mac-dmg.sh" "$dmg" "$want"
echo "Signed, notarized and stapled: $dmg"
