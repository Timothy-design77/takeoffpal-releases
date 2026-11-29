"""Ship's actual Mac gate (its bash from ship.yml) with Apple's tools stubbed; Linux or macOS, no secrets.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_ship_mac_gate.py

Proves: an unsigned DMG passes only under "optional" with an unsigned_exceptions entry for this exact tag and file (the
gate never reads the note); "required" refuses it even with no secret anywhere; any signed DMG must carry exactly "Developer ID Application: <signer> (<pinned team>)" on the DMG and
on the app inside it, be stapled, and be notarized for both the DMG and the app; a missing pinned team is refused.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
GATE = "When the policy requires it or the DMG carries any signature, it must be the LLC's, notarized and stapled"
BODY = next(s for s in yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())['jobs']['check']['steps']
            if s.get('name') == GATE)['run']
GOOD = 'Developer ID Application: TakeoffPal LLC (TEAM123456)'

STUBS = {
    'gh': '''#!/bin/sh
# gh release download <tag> -R <repo> -p latest.json -D <dir>
while [ $# -gt 0 ]; do [ "$1" = -D ] && dir=$2; shift; done
mkdir -p "$dir" && cp "$FAKE_NOTE" "$dir/latest.json"
''',
    'codesign': '''#!/bin/sh
target=$(eval echo \\${$#})
case "$target" in *.app) auth=$FAKE_AUTH_APP ;; *) auth=$FAKE_AUTH_DMG ;; esac
[ -n "$auth" ] || { echo "$target: code object is not signed at all" >&2; exit 1; }
case " $* " in *" -dvv "*) echo "Authority=$auth" >&2 ;; esac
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
while [ $# -gt 0 ]; do [ "$1" = -mountpoint ] && mkdir -p "$2/TakeoffPal.app"; shift; done
exit 0
''',
}


class ShipMacGate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        stubs = self.root / 'stubs'
        stubs.mkdir()
        for name, text in STUBS.items():
            (stubs / name).write_text(text)
            (stubs / name).chmod(0o755)
        (self.root / 'in').mkdir()
        (self.root / 'in/TakeoffPal-Mac-arm64.dmg').write_bytes(b'dmg')
        self.env = {**os.environ, 'PATH': f'{stubs}{os.pathsep}{os.environ["PATH"]}', 'RUNNER_TEMP': str(self.root),
                    'TAG': 'v5.2.0-9212fa1f', 'GITHUB_REPOSITORY': 'Timothy-design77/takeoffpal-releases',
                    'FAKE_NOTE': str(self.root / 'note.json'), 'FAKE_AUTH_DMG': '', 'FAKE_AUTH_APP': '',
                    'FAKE_GK_OPEN': 'Notarized Developer ID', 'FAKE_GK_EXEC': 'Notarized Developer ID',
                    'FAKE_STAPLED': '1'}
        for name in [n for n in self.env if n.startswith('APPLE_')]:
            self.env.pop(name)

    def tearDown(self):
        self.temp.cleanup()

    def gate(self, label, expected, rule='optional', team='TEAM123456', exception=None, **fake):
        checkout = self.root / 'checkout'
        shutil.rmtree(checkout, ignore_errors=True)
        (checkout / '.github').mkdir(parents=True)
        shutil.copy(REPO / '.github/windows-sign-tools.py', checkout / '.github/')
        policy = json.loads((REPO / '.github/signing-policy.json').read_text())
        approved = hashlib.sha256(b'dmg').hexdigest()
        exceptions = {None: [], 'exact': [{'tag': 'v5.2.0-9212fa1f', 'TakeoffPal-Mac-arm64.dmg': approved}],
                      'other tag': [{'tag': 'v5.2.0-b8d77e98', 'TakeoffPal-Mac-arm64.dmg': approved}],
                      'other bytes': [{'tag': 'v5.2.0-9212fa1f', 'TakeoffPal-Mac-arm64.dmg': 'f' * 64}]}[exception]
        policy.update(mac=rule, apple_team_id=team, unsigned_exceptions=exceptions)
        (checkout / '.github/signing-policy.json').write_text(json.dumps(policy))
        (self.root / 'note.json').write_text(json.dumps({'sequence': 5, 'windows': {}, 'mac': {}}))
        env = {**self.env, **{f'FAKE_{k.upper()}': v for k, v in fake.items()}}
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', BODY], cwd=checkout, env=env,
                                capture_output=True, text=True)
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, result.stdout + result.stderr)
        flag = self.root / 'verified/TakeoffPal-Mac-arm64.dmg.signed'
        self.recorded = flag.read_text().strip() if flag.exists() else None
        flag.unlink(missing_ok=True)
        return result.stdout + result.stderr

    def test_unsigned(self):
        self.gate("optional, unsigned, Tim's exact exception: allowed", 0, exception='exact')
        self.assertEqual(self.recorded, '0')
        self.gate('optional, unsigned, no exception: refused', 1)
        self.gate('exception for another tag: refused', 1, exception='other tag')
        self.gate('exception for other bytes: refused', 1, exception='other bytes')
        self.gate('required, unsigned, even with an exception: refused', 1, rule='required', exception='exact')

    def test_signed_must_be_exactly_the_llc_and_notarized(self):
        ok = dict(auth_dmg=GOOD, auth_app=GOOD)
        self.gate('required, LLC on DMG and app, notarized, stapled: allowed', 0, rule='required', **ok)
        self.assertEqual(self.recorded, '1')
        self.gate('optional but signed: still checked and allowed', 0, **ok)
        self.gate('DMG signed by someone else: refused', 1, rule='required', auth_dmg='Developer ID Application: '
                  'Some Person (TEAM123456)', auth_app=GOOD)
        self.gate('app inside signed by another team: refused', 1, rule='required', auth_dmg=GOOD,
                  auth_app='Developer ID Application: TakeoffPal LLC (OTHER12345)')
        self.gate('app inside unsigned: refused', 1, rule='required', auth_dmg=GOOD, auth_app='')
        self.gate('optional, DMG signed in another name: refused', 1, auth_dmg='Developer ID Application: X (Y)',
                  auth_app=GOOD)
        self.gate('not stapled: refused', 1, rule='required', stapled='0', **ok)
        self.gate('DMG signed but not notarized: refused', 1, rule='required', gk_open='Developer ID', **ok)
        self.gate('app not notarized: refused', 1, rule='required', gk_exec='Developer ID', **ok)
        self.gate('no pinned team: refused', 1, rule='required', team='', **ok)
        self.gate('bad policy value: refused', 1, rule='Required', **ok)


if __name__ == '__main__':
    unittest.main(verbosity=2)
