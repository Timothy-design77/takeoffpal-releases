#!/usr/bin/env bash
# Self-test for .github/sign-and-notarize-mac.sh (and the check-mac-dmg.sh it ends with) with Apple's tools stubbed
# (runs on Linux or macOS, no secrets, no network). Proves: no secrets -> the unsigned DMG and exit 0; some secrets ->
# exit 1; all secrets -> every Mach-O signed deepest first, then the app, the DMG, notarize, staple and verify, in that
# order, with no secret in the output; the bundle's build-manifest.json refreshed for exactly the signed files; and a
# refusal for a certificate not in the LLC's name, a notary rejection, and Gatekeeper not saying "Notarized Developer ID".
# Usage: .github/tests/mac-sign-selftest.sh   (exit 0 = every case passed)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
script="$here/../sign-and-notarize-mac.sh"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
fails=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }

# Stubs: each logs its arguments to $STUB_LOG; behaviour is set by FAKE_* variables.
stubs="$root/stubs"
mkdir -p "$stubs"
cat > "$stubs/security" << 'EOF'
#!/usr/bin/env bash
echo "security $*" >> "$STUB_LOG"
if [ "$1" = find-identity ]; then
  printf '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "%s"\n     1 valid identities found\n' "$FAKE_IDENTITY"
fi
EOF
cat > "$stubs/codesign" << 'EOF'
#!/usr/bin/env bash
echo "codesign $*" >> "$STUB_LOG"
case " $* " in *" -dvv "*) echo "Authority=$FAKE_IDENTITY" >&2 ;; esac
# Signing rewrites the file, as real codesign does (an embedded signature); bundles and the DMG are left alone here.
if [ "$1" = --force ]; then
  target="${!#}"
  [ -f "$target" ] && case "$target" in *.dmg) ;; *) printf 'SIGNATURE' >> "$target" ;; esac
  [ -n "${FAKE_ALSO_CHANGE:-}" ] && printf 'x' >> "$FAKE_ALSO_CHANGE"
fi
exit 0
EOF
cat > "$stubs/xcrun" << 'EOF'
#!/usr/bin/env bash
echo "xcrun $*" >> "$STUB_LOG"
if [ "$1 $2" = "notarytool submit" ]; then printf 'id=4f0c\nstatus=%s\n' "$FAKE_NOTARY"; fi
EOF
cat > "$stubs/plutil" << 'EOF'
#!/usr/bin/env bash
# plutil -extract <key> raw -o - <file>
grep "^$2=" "$6" | cut -d= -f2
EOF
cat > "$stubs/spctl" << 'EOF'
#!/usr/bin/env bash
echo "spctl $*" >> "$STUB_LOG"
echo "accepted" >&2
echo "source=$FAKE_SPCTL" >&2
EOF
cat > "$stubs/hdiutil" << 'EOF'
#!/usr/bin/env bash
echo "hdiutil $*" >> "$STUB_LOG"
case "$1" in
  # The image holds the app as it was when the DMG was made, not the live staging folder.
  create) : > "${!#}"; rm -rf "$STUB_LOG.image"; mkdir -p "$STUB_LOG.image"; cp -R "$FAKE_APP_SRC" "$STUB_LOG.image/" ;;
  attach) for ((i = 1; i <= $#; i++)); do
      if [ "${!i}" = -mountpoint ]; then j=$((i + 1)); mkdir -p "${!j}"; cp -R "$STUB_LOG.image/Takeoff Pal.app" "${!j}/"; fi
    done ;;
esac
exit 0
EOF
chmod +x "$stubs"/*

# A small app with real Mach-O headers (so `file` reports Mach-O) and one non-Mach-O file.
macho() {  # macho <path> <filetype: 2 executable, 6 dylib>
  mkdir -p "$(dirname "$1")"
  # shellcheck disable=SC2059  # the file type byte is spliced into the format on purpose
  printf '\xcf\xfa\xed\xfe\x0c\x00\x00\x01\x00\x00\x00\x00'"$(printf '\\x%02x' "$2")"'\x00\x00\x00' > "$1"
  head -c 16 /dev/zero >> "$1"
}
make_app() {
  local folder=$1 app="$1/Takeoff Pal.app/Contents"
  rm -rf "$folder"
  mkdir -p "$app/MacOS"
  # shellcheck disable=SC2016  # the launcher text is written literally
  printf '#!/bin/sh\nexec "$(dirname "$0")/AppRun"\n' > "$app/MacOS/TakeoffPal"
  macho "$app/Resources/bundle/runtime/bin/python3" 2
  macho "$app/Resources/bundle/runtime/lib/python3.12/lib-dynload/_ssl.so" 6
  macho "$app/Resources/bundle/reader/codex/bin/codex" 2
  macho "$app/Resources/bundle/reader/codex/lib/helper.dylib" 6
  echo 'not code' > "$app/Resources/bundle/library.txt"
  python3 - "$app/Resources/bundle" << 'PY'
import hashlib, json, sys
from pathlib import Path
b = Path(sys.argv[1])
files = {p.relative_to(b).as_posix(): {'bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
         for p in sorted(b.rglob('*')) if p.is_file()}
(b / 'build-manifest.json').write_text(json.dumps({'source_commit': '9212fa1f' + '0' * 32, 'files': files}))
PY
}

# A policy with the LLC's Team ID recorded (the real one has none yet).
policy="$root/policy.json"
python3 -c 'import json, sys; p = json.load(open(sys.argv[1])); p["apple_team_id"] = "TEAM123456"; json.dump(p, open(sys.argv[2], "w"))' \
  "$here/../signing-policy.json" "$policy"

SECRETS=(APPLE_DEVELOPER_ID_P12 APPLE_DEVELOPER_ID_P12_PASSWORD APPLE_API_KEY APPLE_API_KEY_ID APPLE_API_ISSUER)
run() {  # run <case> <secret count: all|none|some> [VAR=value ...]; sets $code, $out, $log
  local name=$1 which=$2; shift 2
  local case_dir="$root/$name"
  mkdir -p "$case_dir/tmp"
  make_app "$case_dir/disk"
  export STUB_LOG="$case_dir/calls.log"
  : > "$STUB_LOG"
  local -a envs=(PATH="$stubs:$PATH" RUNNER_TEMP="$case_dir/tmp" STUB_LOG="$STUB_LOG" APPLE_POLICY="$policy"
    FAKE_APP_SRC="$case_dir/disk/Takeoff Pal.app"
    FAKE_IDENTITY="Developer ID Application: TakeoffPal LLC (TEAM123456)" FAKE_NOTARY=Accepted
    FAKE_SPCTL="Notarized Developer ID")
  case $which in
    all) envs+=(APPLE_DEVELOPER_ID_P12="$(printf 'p12-secret-bytes' | base64)" APPLE_DEVELOPER_ID_P12_PASSWORD=pw-secret-value
      APPLE_API_KEY="-----BEGIN PRIVATE KEY-----key-secret-value" APPLE_API_KEY_ID=KEYID12345
      APPLE_API_ISSUER=issuer-secret-value) ;;
    some) envs+=(APPLE_DEVELOPER_ID_P12="$(printf 'p12-secret-bytes' | base64)" APPLE_API_KEY_ID=KEYID12345) ;;
  esac
  envs+=("$@")
  code=0
  local -a unset=(-u APPLE_POLICY)
  for name in "${SECRETS[@]}"; do unset+=(-u "$name"); done
  out="$(env "${unset[@]}" "${envs[@]}" \
    bash "$script" "$case_dir/disk" "$case_dir/out.dmg" 2>&1)" || code=$?
  log="$(cat "$STUB_LOG")"
  dmg_made=0
  if [ -e "$case_dir/out.dmg" ]; then dmg_made=1; fi
}
line() { grep -n -F -- "$1" <<< "$log" | head -1 | cut -d: -f1; }
line_end() { awk -v s="$1" 'length($0) >= length(s) && substr($0, length($0) - length(s) + 1) == s {print NR; exit}' <<< "$log"; }

# 1. No secrets: unsigned DMG, exit 0, nothing signed.
run none none
if [ "$code" = 0 ] && [ "$dmg_made" = 1 ] && ! grep -q '^codesign' <<< "$log" && grep -q 'unsigned' <<< "$out"; then
  pass "no secrets: unsigned DMG, exit 0, no codesign"
else fail "no secrets (code=$code dmg=$dmg_made)"; fi

# 2. Some secrets: refuse.
run some some
if [ "$code" != 0 ] && [ "$dmg_made" = 0 ] && grep -q 'Set all five or none' <<< "$out"; then
  pass "partial secrets: exit $code, no DMG"
else fail "partial secrets (code=$code dmg=$dmg_made)"; fi

# 3. All secrets: full sequence.
run all all
ok=1
[ "$code" = 0 ] || { echo "  exit $code"; echo "$out" | tail -5; ok=0; }
grep -q 'Signed, notarized and stapled' <<< "$out" || ok=0
# Nothing secret reaches the job log ($out). The .p12 and the .p8 also never appear in any command line ($log); the
# .p12 password and the key and issuer IDs are command-line arguments of Apple's own tools on the runner.
for secret in p12-secret "$(printf 'p12-secret-bytes' | base64)" pw-secret-value key-secret-value issuer-secret-value KEYID12345; do
  grep -q -- "$secret" <<< "$out" && { echo "  $secret appears in the job log"; ok=0; }
done
for secret in p12-secret "$(printf 'p12-secret-bytes' | base64)" key-secret-value; do
  grep -q -- "$secret" <<< "$log" && { echo "  $secret appears in a command line"; ok=0; }
done
signed="$(grep -c '^codesign --force --timestamp --options runtime --sign 0123456789ABCDEF0123456789ABCDEF01234567 --entitlements ' <<< "$log" || true)"
[ "$signed" = 5 ] || { echo "  $signed of 4 Mach-O files plus the app signed with the runtime and entitlements"; ok=0; }
grep -q 'library.txt' <<< "$log" && { echo "  a non-Mach-O file was signed"; ok=0; }
grep -q 'MacOS/TakeoffPal$' <<< "$(grep '^codesign --force' <<< "$log")" && { echo "  the shell launcher was signed as Mach-O"; ok=0; }
deep="$(line 'lib-dynload/_ssl.so')" shallow="$(line 'runtime/bin/python3')" appl="$(line_end " $root/all/disk/Takeoff Pal.app")"
create="$(line 'hdiutil create')" dmgsign="$(line_end "codesign --force --timestamp --sign 0123456789ABCDEF0123456789ABCDEF01234567 $root/all/out.dmg")"
submit="$(line 'notarytool submit')" staple="$(line 'stapler staple')" validate="$(line 'stapler validate')"
gate="$(line 'spctl -a -vvv -t open')" exec_gate="$(line 'spctl -a -vvv -t exec')"
order="$deep $shallow $appl $create $dmgsign $submit $staple $validate $gate $exec_gate"
sorted="$(tr ' ' '\n' <<< "$order" | sort -n | tr '\n' ' ' | sed 's/ $//')"
if [ "$(wc -w <<< "$order" | tr -d " ")" != 10 ] || [ "$order" != "$sorted" ]; then echo "  order: $order"; ok=0; fi
if [ "$ok" = 1 ]; then
  pass "all secrets: signed deepest first, app, DMG, notarized, stapled, verified; no secret in the log"
else fail "all secrets"; fi

# 4. A certificate in another name (for example a personal one): refuse before signing anything.
run personal all FAKE_IDENTITY="Developer ID Application: Some Person (TEAM123456)"
if [ "$code" != 0 ] && ! grep -q '^codesign' <<< "$log" && grep -q 'TakeoffPal LLC (TEAM123456)' <<< "$out"; then
  pass "certificate not in the LLC's name: refused, nothing signed"
else fail "personal certificate (code=$code)"; fi

# 5. The notary service rejects: fail, fetch the log, never staple.
run invalid all FAKE_NOTARY=Invalid
if [ "$code" != 0 ] && grep -q 'notarytool log' <<< "$log" && ! grep -q 'stapler staple' <<< "$log"; then
  pass "notary Invalid: fails, fetches the notary log, no staple"
else fail "notary Invalid (code=$code)"; fi

# 6. Gatekeeper accepts it only as signed, not notarized: fail.
run gatekeeper all FAKE_SPCTL="Developer ID"
if [ "$code" != 0 ] && grep -q 'Gatekeeper rejects' <<< "$out"; then
  pass "Gatekeeper without Notarized Developer ID: fails"
else fail "Gatekeeper not notarized (code=$code)"; fi

# 7. The expected identity is exactly signing-policy.json's signer and apple_team_id.
renamed="$root/renamed.json"
python3 -c 'import json, sys; p = json.load(open(sys.argv[1])); p["signer"] = "TAKEOFFPAL LLC"; json.dump(p, open(sys.argv[2], "w"))' \
  "$policy" "$renamed"
run rename all FAKE_IDENTITY="Developer ID Application: TAKEOFFPAL LLC (TEAM123456)" APPLE_POLICY="$renamed"
if [ "$code" = 0 ]; then pass "the policy's signer and team match the certificate exactly"; else fail "signer rename (code=$code)"; fi
run otherteam all FAKE_IDENTITY="Developer ID Application: TakeoffPal LLC (OTHER12345)"
if [ "$code" != 0 ] && ! grep -q '^codesign' <<< "$log" && grep -q 'TakeoffPal LLC (TEAM123456)' <<< "$out"; then
  pass "a certificate in the same name but another team: refused, nothing signed"
else fail "other team (code=$code)"; fi
unpinned="$root/unpinned.json"
python3 -c 'import json, sys; p = json.load(open(sys.argv[1])); p["apple_team_id"] = ""; json.dump(p, open(sys.argv[2], "w"))' \
  "$policy" "$unpinned"
run noteam all APPLE_POLICY="$unpinned"
if [ "$code" != 0 ] && ! grep -q -e '^security' -e '^codesign' <<< "$log" && grep -q 'apple_team_id' <<< "$out"; then
  pass "no apple_team_id in the policy: refused before any keychain or signing"
else fail "no team pin (code=$code)"; fi
echo
# 9. The bundle's build-manifest.json follows signing: refreshed for exactly the signed files before sealing, and the
#    app mounted from the final DMG matches it (what Estimator's release gate checks).
run manifest all
bundle="$root/manifest/disk/Takeoff Pal.app/Contents/Resources/bundle"
if [ "$code" = 0 ] && python3 "$here/../mac-manifest.py" check "$bundle" > /dev/null && grep -q 'refreshed 4 signed files' <<< "$out" \
    && grep -qa 'SIGNATURE' "$bundle/runtime/bin/python3"; then
  pass "build-manifest.json refreshed for the 4 signed files; the final app matches it"
else fail "manifest refresh (code=$code)"; fi
# 10. A pristine bundle that differs from its manifest is refused before anything is signed.
make_app "$root/tampered2/disk"
printf 'x' >> "$root/tampered2/disk/Takeoff Pal.app/Contents/Resources/bundle/library.txt"
mkdir -p "$root/tampered2/tmp"
code=0
out="$(env PATH="$stubs:$PATH" RUNNER_TEMP="$root/tampered2/tmp" STUB_LOG="$root/tampered2.log" APPLE_POLICY="$policy" \
  FAKE_APP_SRC="$root/tampered2/disk/Takeoff Pal.app" FAKE_IDENTITY="Developer ID Application: TakeoffPal LLC (TEAM123456)" \
  FAKE_NOTARY=Accepted FAKE_SPCTL="Notarized Developer ID" APPLE_DEVELOPER_ID_P12="$(printf p12 | base64)" \
  APPLE_DEVELOPER_ID_P12_PASSWORD=pw APPLE_API_KEY=k APPLE_API_KEY_ID=KEYID12345 APPLE_API_ISSUER=i \
  bash "$script" "$root/tampered2/disk" "$root/tampered2/out.dmg" 2>&1)" || code=$?
if [ "$code" != 0 ] && grep -q 'pristine bundle differs' <<< "$out" && ! grep -q '^codesign --force' "$root/tampered2.log" 2> /dev/null; then
  pass "pristine bundle not matching its manifest: refused before signing"
else fail "pristine mismatch (code=$code)"; fi
# 11. Signing that changes anything besides the signed Mach-O files is refused before the app is sealed.
run sidechange all FAKE_ALSO_CHANGE="$root/sidechange/disk/Takeoff Pal.app/Contents/Resources/bundle/library.txt"
if [ "$code" != 0 ] && grep -q 'should not have changed' <<< "$out"; then
  pass "an unexpected file change during signing: refused"
else fail "unexpected change (code=$code)"; fi

if [ "$fails" != 0 ]; then echo "mac-sign-selftest: $fails failed"; exit 1; fi
echo "mac-sign-selftest: all cases passed"
