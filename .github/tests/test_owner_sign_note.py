"""tools/owner-sign-note.py with a throwaway key in a scratch checkout (its pinned key is the scratch one); no network.

  uv run --no-project --with cryptography==46.0.3 python -I .github/tests/test_owner_sign_note.py

Proves: the escrow challenge passes only for the pinned key; the note is signed only after Tim types the exact tag, is
byte-for-byte the update_note.py format, verifies with the pinned key and passes release-check.py's note rules; a draft
that already has a note, digests the preflight didn't check, or a wrong key are refused.
"""
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

REPO = Path(__file__).resolve().parents[2]
TAG, COMMIT = 'v5.2.0-9212fa1f', '9212fa1f' + '1' * 32
SHAS = {'TakeoffPal-Setup.exe': 'a' * 64, 'TakeoffPal-Mac-arm64.dmg': 'b' * 64, 'TakeoffPal-Linux-x86_64.AppImage': 'c' * 64}


class OwnerSignNote(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'checkout/tools').mkdir(parents=True)
        (self.root / 'checkout/.github').mkdir()
        shutil.copy(REPO / 'tools/owner-sign-note.py', self.root / 'checkout/tools/')
        self.key = Ed25519PrivateKey.generate()
        self.public = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        (self.root / 'checkout/.github/update-public-key.txt').write_text(self.public + '\n')
        self.keyfile = self.root / 'escrow.key'
        self.keyfile.write_text(base64.b64encode(self.key.private_bytes_raw()).decode() + '\n')
        assets = [{'name': n, 'size': 1000 + i, 'digest': f'sha256:{d}'} for i, (n, d) in enumerate(SHAS.items())]
        assets += [{'name': f'{n}.sha256', 'size': 90, 'digest': 'sha256:' + 'd' * 64} for n in SHAS]
        self.release = {'tagName': TAG, 'isDraft': True, 'assets': assets}
        self.result = {'result': 'pass', 'tag': TAG, 'releases_sha': 'e' * 40, 'estimator_commit': COMMIT,
                       'assets': {**SHAS, **{f'{n}.sha256': 'd' * 64 for n in SHAS}}}

    def tearDown(self):
        self.temp.cleanup()

    def run_tool(self, *args, typed=TAG, keyfile=None):
        (self.root / 'release.json').write_text(json.dumps(self.release))
        (self.root / 'result.json').write_text(json.dumps(self.result))
        return subprocess.run([sys.executable, '-I', str(self.root / 'checkout/tools/owner-sign-note.py'), *args],
                              input=typed + '\n', capture_output=True, text=True)

    def note(self, *extra, typed=TAG, keyfile=None):
        return self.run_tool('note', str(keyfile or self.keyfile), str(self.root / 'release.json'),
                             str(self.root / 'result.json'), '5', str(self.root / 'out'), *extra, typed=typed)

    def test_challenge(self):
        result = self.run_tool('challenge', str(self.keyfile))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.keyfile.read_text().strip(), result.stdout + result.stderr)
        other = self.root / 'other.key'
        other.write_text(base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw()).decode())
        self.assertEqual(self.run_tool('challenge', str(other)).returncode, 1)

    def test_note_signed_only_as_confirmed(self):
        result = self.note()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = (self.root / 'out/latest.json').read_bytes()
        signature = base64.b64decode((self.root / 'out/latest.json.sig').read_text())
        Ed25519PublicKey.from_public_bytes(base64.b64decode(self.public)).verify(signature, data)
        note = json.loads(data)
        self.assertEqual(data, (json.dumps(note, indent=2) + '\n').encode())  # update_note.py's exact format
        self.assertEqual(list(note), ['sequence', 'windows', 'linux'])
        self.assertEqual(note['windows'], {'commit': COMMIT, 'url': f'https://github.com/Timothy-design77/takeoffpal-'
                                           f'releases/releases/download/{TAG}/TakeoffPal-Setup.exe',
                                           'bytes': 1000, 'sha256': 'a' * 64})
        self.assertNotIn(self.keyfile.read_text().strip(), result.stdout + result.stderr)
        shutil.rmtree(self.root / 'out')
        self.assertEqual(self.note('--mac').returncode, 0)
        self.assertIn('mac', json.loads((self.root / 'out/latest.json').read_text()))

    def test_refusals(self):
        self.assertEqual(self.note(typed='yes').returncode, 1)
        self.assertFalse((self.root / 'out').exists())
        self.release['assets'].append({'name': 'latest.json', 'size': 1, 'digest': 'sha256:' + 'f' * 64})
        self.assertEqual(self.note().returncode, 1)
        self.release['assets'].pop()
        self.result['assets']['TakeoffPal-Setup.exe'] = 'f' * 64
        self.assertEqual(self.note().returncode, 1)
        self.result['assets']['TakeoffPal-Setup.exe'] = 'a' * 64
        self.result['estimator_commit'] = '9212fa1f'
        self.assertEqual(self.note().returncode, 1)
        self.result['estimator_commit'] = COMMIT
        other = self.root / 'other.key'
        other.write_text(base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw()).decode())
        self.assertEqual(self.note(keyfile=other).returncode, 1)
        self.release['isDraft'] = False
        self.assertEqual(self.note().returncode, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
