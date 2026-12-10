"""Ship's actual Mac gate (its bash from ship.yml, which runs check-mac-dmg.sh) with Apple's tools stubbed; Linux or
macOS, no secrets.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_ship_mac_gate.py

Proves: signing-policy.json and the DMG decide, never the note or which secrets exist. An unsigned DMG (an auto build
with no Apple secrets) passes under "optional" and is refused under "required"; a signature codesign cannot read is
refused; any signed DMG must carry exactly "Developer ID Application: <signer> (<apple_team_id>)" on the DMG and on the
app inside it, be stapled, and be notarized for both. The gate records the DMG's SHA-256 and whether it was verified as
signed, for publish. With REAL_DMG set (macOS), the gate also runs with Apple's real tools on that unsigned DMG.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
GATE = "Mac gate - signing-policy.json and the DMG decide; a signed DMG must be the LLC's, notarized and stapled"
BODY = next(s for s in yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())['jobs']['check']['steps']
            if s.get('name') == GATE)['run']
GOOD = 'Developer ID Application: TakeoffPal LLC (TEAM123456)'

STUBS = {
    'codesign': '''#!/bin/sh
for target; do :; done
case "$target" in *.app) auth=$FAKE_AUTH_APP ;; *) auth=$FAKE_AUTH_DMG ;; esac
[ -n "$auth" ] || { echo "$target: code object is not signed at all" >&2; exit 1; }
[ "$auth" != BROKEN ] || { echo "$target: invalid signature (code or signature have been modified)" >&2; exit 1; }
case " $* " in *" -dvv "*) echo "Authority=$auth" >&2; echo "Authority=Developer ID Certification Authority" >&2 ;; esac
exit 0
''',
    'spctl': '''#!/bin/sh
case " $* " in *" exec "*) source=$FAKE_GK_EXEC ;; *) source=$FAKE_GK_OPEN ;; esac
echo "accepted" >&2; echo "source=$source" >&2
''',
    'xcrun': '''#!/bin/sh
[ "$FAKE_STAPLED" = 1 ] || { echo "does not have a ticket stapled to it" >&2; exit 65; }
echo "The validate action worked!"
''',
    'hdiutil': '''#!/bin/sh
while [ $# -gt 0 ]; do
  if [ "$1" = -mountpoint ]; then
    mkdir -p "$2/TakeoffPal.app/Contents/Resources/bundle"
    echo '{"files": {}}' > "$2/TakeoffPal.app/Contents/Resources/bundle/build-manifest.json"
  fi
  shift
done
exit 0
''',
}


class ShipMacGate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.stubs = self.root / 'stubs'
        self.stubs.mkdir()
        for name, text in STUBS.items():
            (self.stubs / name).write_text(text)
            (self.stubs / name).chmod(0o755)
        (self.root / 'in').mkdir()
        (self.root / 'in/TakeoffPal-Mac-arm64.dmg').write_bytes(b'dmg')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('APPLE_')}
        self.env.update(RUNNER_TEMP=str(self.root), FAKE_AUTH_DMG='', FAKE_AUTH_APP='',
                        FAKE_GK_OPEN='Notarized Developer ID', FAKE_GK_EXEC='Notarized Developer ID', FAKE_STAPLED='1')

    def tearDown(self):
        self.temp.cleanup()

    def gate(self, label, expected, rule='optional', team='TEAM123456', stubbed=True, **fake):
        checkout = self.root / 'checkout'
        shutil.rmtree(checkout, ignore_errors=True)
        (checkout / '.github').mkdir(parents=True)
        for name in ('check-mac-dmg.sh', 'mac-manifest.py'):
            shutil.copy(REPO / '.github' / name, checkout / '.github')
        policy = json.loads((REPO / '.github/signing-policy.json').read_text())
        policy.update(mac=rule, apple_team_id=team)
        (checkout / '.github/signing-policy.json').write_text(json.dumps(policy))
        env = {**self.env, **{f'FAKE_{k.upper()}': v for k, v in fake.items()}}
        if stubbed:
            env['PATH'] = f'{self.stubs}{os.pathsep}{env["PATH"]}'
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', BODY], cwd=checkout, env=env,
                                capture_output=True, text=True)
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, result.stdout + result.stderr)
        verified = self.root / 'mac-verified/TakeoffPal-Mac-arm64.dmg'  # what publish may ship
        self.verified = verified.read_text().split() if verified.exists() else None
        verified.unlink(missing_ok=True)
        return result.stdout + result.stderr

    def test_unsigned(self):
        out = self.gate('optional, unsigned (an auto build with no Apple secrets): allowed', 0)
        self.assertIn('Unsigned Mac DMG allowed', out)
        self.assertEqual(self.verified, [hashlib.sha256(b'dmg').hexdigest(), '0'])
        self.gate('required, unsigned: refused', 1, rule='required')
        self.assertIsNone(self.verified)
        self.gate('optional, a signature codesign cannot read: refused, not treated as unsigned', 1, auth_dmg='BROKEN')

    def test_signed_must_be_the_llc_and_notarized(self):
        ok = dict(auth_dmg=GOOD, auth_app=GOOD)
        out = self.gate('required, LLC on DMG and app, notarized, stapled: allowed', 0, rule='required', **ok)
        self.assertIn(f'DMG and app: {GOOD}, notarized and stapled', out)
        self.assertEqual(self.verified, [hashlib.sha256(b'dmg').hexdigest(), '1'])
        self.gate('optional but signed: still checked and allowed', 0, **ok)
        self.gate('DMG signed in another name: refused', 1, rule='required',
                  auth_dmg='Developer ID Application: Timothy Dunkin (TEAM123456)', auth_app=GOOD)
        self.gate('optional, DMG signed in another name: refused', 1, auth_dmg='Developer ID Application: X (Y)',
                  auth_app=GOOD)
        self.gate('app inside signed by another team: refused', 1, rule='required', auth_dmg=GOOD,
                  auth_app='Developer ID Application: TakeoffPal LLC (OTHER12345)')
        self.gate('app inside unsigned: refused', 1, rule='required', auth_dmg=GOOD, auth_app='')
        self.gate('not stapled: refused', 1, rule='required', stapled='0', **ok)
        self.gate('DMG signed but not notarized: refused', 1, rule='required', gk_open='Developer ID', **ok)
        self.gate('app not notarized: refused', 1, rule='required', gk_exec='Developer ID', **ok)
        self.gate('bad policy value: refused', 1, rule='Required', **ok)
        self.gate('DMG and app from another team with the same name: refused', 1, rule='required',
                  auth_dmg='Developer ID Application: TakeoffPal LLC (OTHER12345)',
                  auth_app='Developer ID Application: TakeoffPal LLC (OTHER12345)')
        self.gate('no apple_team_id recorded: a signed DMG is refused', 1, team='', **ok)

    @unittest.skipUnless(os.environ.get('REAL_DMG'), 'REAL_DMG (an unsigned DMG made on macOS) not given')
    def test_real_unsigned_dmg(self):
        shutil.copy(os.environ['REAL_DMG'], self.root / 'in/TakeoffPal-Mac-arm64.dmg')
        out = self.gate('real tools, unsigned DMG, optional: allowed', 0, stubbed=False)
        self.assertIn('Unsigned Mac DMG allowed', out)
        self.gate('real tools, unsigned DMG, required: refused', 1, rule='required', stubbed=False)


if __name__ == '__main__':
    unittest.main(verbosity=2)
