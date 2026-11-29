"""Tests for .github/release-check.py (Ship's publish step) with a throwaway Ed25519 key; no network, no secret.

  uv run --no-project --with cryptography==46.0.3 python -I .github/tests/test_release_check.py

Proves publication fails on: a stale sidecar, an installer replaced after its check, an invalid or foreign note
signature, a sequence that is not higher than Latest's, a wrong tag url, size, digest or commit, a missing or extra
asset, and any asset GitHub reports as changed between the check and publishing.
"""
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SCRIPT = Path(__file__).resolve().parents[1] / 'release-check.py'
REPO, TAG = 'Timothy-design77/takeoffpal-releases', 'v5.2.0-9212fa1f'
COMMIT = '9212fa1f' + '1' * 32
INSTALLERS = {'windows': 'TakeoffPal-Setup.exe', 'mac': 'TakeoffPal-Mac-arm64.dmg',
              'linux': 'TakeoffPal-Linux-x86_64.AppImage'}


class ReleaseCheck(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.draft, self.verified = self.root / 'draft', self.root / 'verified'
        self.draft.mkdir()
        self.verified.mkdir()
        self.key = Ed25519PrivateKey.generate()
        self.public = self.root / 'key.txt'
        self.public.write_text(base64.b64encode(self.key.public_key().public_bytes_raw()).decode() + '\n')
        for name in INSTALLERS.values():
            (self.draft / name).write_bytes(f'{name} bytes'.encode())
            digest = hashlib.sha256((self.draft / name).read_bytes()).hexdigest()
            (self.draft / f'{name}.sha256').write_text(f'{digest}  {name}\n')
            (self.verified / f'{name}.sha256').write_text(digest + '\n')
        self.previous = self.root / 'previous.json'
        self.previous.write_text(json.dumps({'sequence': 4}))
        self.write_note(5, ('windows',))

    def tearDown(self):
        self.temp.cleanup()

    def entry(self, system):
        name = INSTALLERS[system]
        path = self.draft / name
        return {'commit': COMMIT, 'url': f'https://github.com/{REPO}/releases/download/{TAG}/{name}',
                'bytes': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}

    def write_note(self, sequence, systems, edit=None, key=None):
        note = {'sequence': sequence, **{s: self.entry(s) for s in systems}}
        if edit:
            edit(note)
        data = (json.dumps(note, indent=2) + '\n').encode()
        (self.draft / 'latest.json').write_bytes(data)
        (self.draft / 'latest.json.sig').write_text(base64.b64encode((key or self.key).sign(data)).decode() + '\n')

    def check(self, expected, previous=None):
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), 'check', str(self.draft), str(self.verified), REPO,
                                 TAG, str(self.public), str(previous or self.previous), str(self.root / 'approved.json')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stderr

    def test_good_set_passes_and_records_every_digest(self):
        self.check(0)
        self.write_note(5, ('windows', 'mac', 'linux'))
        self.check(0)
        approved = json.loads((self.root / 'approved.json').read_text())
        self.assertEqual(len(approved), 8)
        self.check(0, previous='-')

    def test_stale_sidecar(self):
        (self.draft / 'TakeoffPal-Setup.exe.sha256').write_text('0' * 64 + '  TakeoffPal-Setup.exe\n')
        self.assertIn('.sha256 on the draft does not match', self.check(1))

    def test_installer_replaced_after_its_check(self):
        (self.draft / 'TakeoffPal-Mac-arm64.dmg').write_bytes(b'replaced after the macOS leg verified it')
        self.assertIn('not the file the mac check verified', self.check(1))

    def test_invalid_and_foreign_signatures(self):
        (self.draft / 'latest.json').write_bytes((self.draft / 'latest.json').read_bytes().replace(b'5', b'6', 1))
        self.assertIn('not a valid signature', self.check(1))
        self.write_note(5, ('windows',), key=Ed25519PrivateKey.generate())
        self.assertIn('not a valid signature', self.check(1))
        (self.draft / 'latest.json.sig').write_text('not base64!')
        self.check(1)

    def test_sequence_must_rise(self):
        self.write_note(4, ('windows',))
        self.assertIn('not higher', self.check(1))
        self.write_note(True, ('windows',))
        self.check(1)

    def test_entries_must_be_exact(self):
        cases = {
            'url': lambda n: n['windows'].update(url=n['windows']['url'].replace(TAG, 'v5.2.0-beta8-b8d77e98')),
            'bytes': lambda n: n['windows'].update(bytes=n['windows']['bytes'] + 1),
            'sha256': lambda n: n['windows'].update(sha256='f' * 64),
            'commit': lambda n: n['windows'].update(commit='b8d77e98' + '1' * 32),
            'extra key': lambda n: n.update(beta={}),
            'missing windows': lambda n: n.pop('windows'),
        }
        for label, edit in cases.items():
            with self.subTest(label):
                self.write_note(5, ('windows', 'mac'), edit=edit)
                self.check(1)

    def test_asset_set_must_be_exact(self):
        (self.draft / 'notes.txt').write_text('extra')
        self.check(1)
        (self.draft / 'notes.txt').unlink()
        (self.draft / 'TakeoffPal-Linux-x86_64.AppImage.sha256').unlink()
        self.check(1)

    def test_assets_changed_between_check_and_publish(self):
        self.check(0)
        approved = json.loads((self.root / 'approved.json').read_text())

        def digests(release, state):
            path = self.root / 'assets.json'
            path.write_text(json.dumps(release))
            return subprocess.run([sys.executable, '-I', str(SCRIPT), 'digests', str(self.root / 'approved.json'),
                                   str(path), state], capture_output=True, text=True).returncode

        assets = [{'name': n, 'digest': f'sha256:{d}'} for n, d in approved.items()]
        self.assertEqual(digests({'isDraft': True, 'assets': assets}, 'draft'), 0)
        self.assertEqual(digests({'isDraft': False, 'assets': assets}, 'published'), 0)
        self.assertEqual(digests({'isDraft': False, 'assets': assets}, 'draft'), 1)
        swapped = [dict(a, digest='sha256:' + 'e' * 64) if a['name'] == 'TakeoffPal-Setup.exe' else a for a in assets]
        self.assertEqual(digests({'isDraft': True, 'assets': swapped}, 'draft'), 1)
        self.assertEqual(digests({'isDraft': True, 'assets': assets[:-1]}, 'draft'), 1)
        self.assertEqual(digests({'isDraft': True, 'assets': assets + [{'name': 'x', 'digest': 'sha256:00'}]}, 'draft'), 1)
        self.assertEqual(digests({'isDraft': True, 'assets': [dict(a, digest=None) for a in assets]}, 'draft'), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
