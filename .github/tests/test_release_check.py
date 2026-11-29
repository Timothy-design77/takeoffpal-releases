"""Tests for .github/release-check.py (Ship's candidate and publish checks) with a throwaway Ed25519 key; no network.

  uv run --no-project --with cryptography==46.0.3 python -I .github/tests/test_release_check.py

Covers Sol's round-2 cases: a sequence equal to Latest's, a missing baseline, float or out-of-range bytes, a different
full commit sharing the tag's prefix, a mac entry for a DMG the macOS leg didn't verify as signed; plus a stale sidecar,
an asset replaced after the freeze or after its check, a bad signature, a preflight run that isn't the bound one, and
digests changed between the check and publishing.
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
REPO, TAG, SHA = 'Timothy-design77/takeoffpal-releases', 'v5.2.0-9212fa1f', 'a' * 40
COMMIT = '9212fa1f' + '1' * 32
INSTALLERS = {'windows': 'TakeoffPal-Setup.exe', 'mac': 'TakeoffPal-Mac-arm64.dmg',
              'linux': 'TakeoffPal-Linux-x86_64.AppImage'}
digest = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(*args):
    return subprocess.run([sys.executable, '-I', str(SCRIPT), *map(str, args)], capture_output=True, text=True)


class ReleaseCheck(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.draft, self.verified, self.cand = self.root / 'draft', self.root / 'verified', self.root / 'candidate'
        for d in (self.draft, self.verified, self.cand):
            d.mkdir()
        self.key = Ed25519PrivateKey.generate()
        self.public = self.root / 'key.txt'
        self.public.write_text(base64.b64encode(self.key.public_key().public_bytes_raw()).decode() + '\n')
        for name in INSTALLERS.values():
            (self.draft / name).write_bytes(f'{name} bytes'.encode())
            (self.draft / f'{name}.sha256').write_text(f'{digest(self.draft / name)}  {name}\n')
            (self.verified / f'{name}.sha256').write_text(digest(self.draft / name) + '\n')
            (self.verified / f'{name}.signed').write_text('0\n')
        self.previous = self.root / 'previous.json'
        self.previous.write_text(json.dumps({'sequence': 4}))
        self.write_note(5, ('windows',))

    def tearDown(self):
        self.temp.cleanup()

    def entry(self, system):
        name = INSTALLERS[system]
        return {'commit': COMMIT, 'url': f'https://github.com/{REPO}/releases/download/{TAG}/{name}',
                'bytes': (self.draft / name).stat().st_size, 'sha256': digest(self.draft / name)}

    def write_note(self, sequence, systems, edit=None, key=None, refreeze=True):
        note = {'sequence': sequence, **{s: self.entry(s) for s in systems}}
        if edit:
            edit(note)
        data = (json.dumps(note, indent=2) + '\n').encode()
        (self.draft / 'latest.json').write_bytes(data)
        (self.draft / 'latest.json.sig').write_text(base64.b64encode((key or self.key).sign(data)).decode() + '\n')
        if refreeze:
            self.freeze_candidate()

    def freeze_candidate(self):
        (self.cand / 'candidate.json').write_text(json.dumps({p.name: digest(p) for p in self.draft.iterdir()}))
        cand = json.loads((self.cand / 'candidate.json').read_text())
        (self.cand / 'preflight-result.json').write_text(json.dumps({
            'result': 'pass', 'tag': TAG, 'releases_sha': SHA, 'estimator_commit': COMMIT,
            'assets': {n: cand[n] for n in cand if not n.startswith('latest.json')}}))

    def check(self, expected, previous=None):
        result = run('check', self.draft, self.verified, self.cand, REPO, TAG, self.public, previous or self.previous)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stderr

    def test_good_set_passes(self):
        self.check(0)
        (self.verified / 'TakeoffPal-Mac-arm64.dmg.signed').write_text('1\n')
        self.write_note(5, ('windows', 'mac', 'linux'))
        self.check(0)

    def test_mac_entry_needs_a_verified_signed_dmg(self):
        self.write_note(5, ('windows', 'mac'))
        self.assertIn('did not verify a signed', self.check(1))
        (self.verified / 'TakeoffPal-Mac-arm64.dmg.signed').unlink()
        self.check(1)

    def test_sequence_baseline_is_required(self):
        self.write_note(4, ('windows',))
        self.assertIn('not an integer above', self.check(1))  # equal to Latest's
        self.write_note(5, ('windows',))
        self.check(1, previous=self.root / 'missing.json')
        self.check(1, previous='-')
        (self.root / 'bad.json').write_text(json.dumps({'sequence': '4'}))
        self.check(1, previous=self.root / 'bad.json')
        for bad in (True, 5.0):
            self.write_note(bad, ('windows',))
            self.check(1)

    def test_bytes_and_commit_must_match_the_client_and_preflight(self):
        cases = {
            'float bytes': lambda n: n['windows'].update(bytes=float(n['windows']['bytes'])),
            'bool bytes': lambda n: n['windows'].update(bytes=True),
            'size off by one': lambda n: n['windows'].update(bytes=n['windows']['bytes'] + 1),
            'over the client limit': lambda n: n['windows'].update(bytes=(2 << 30) + 1),
            'same prefix, other commit': lambda n: n['windows'].update(commit='9212fa1f' + '2' * 32),
            'entries disagree': lambda n: n['linux'].update(commit='9212fa1f' + '3' * 32),
            'url of another tag': lambda n: n['windows'].update(url=n['windows']['url'].replace(TAG, 'v5.2.0-b8d77e98')),
            'sha256': lambda n: n['windows'].update(sha256='f' * 64),
            'extra key': lambda n: n.update(beta={}),
            'missing windows': lambda n: n.pop('windows'),
        }
        for label, edit in cases.items():
            with self.subTest(label):
                self.write_note(5, ('windows', 'linux'), edit=edit)
                self.check(1)
        self.write_note(5, ('windows',))
        pre = json.loads((self.cand / 'preflight-result.json').read_text())
        (self.cand / 'preflight-result.json').write_text(json.dumps({**pre, 'estimator_commit': '9212fa1f'}))
        self.check(1)

    def test_assets_must_be_the_frozen_candidate(self):
        (self.draft / 'TakeoffPal-Mac-arm64.dmg').write_bytes(b'replaced after the freeze')
        self.assertIn("not the frozen candidate", self.check(1))

    def test_installer_must_be_what_its_leg_verified(self):
        (self.verified / 'TakeoffPal-Setup.exe.sha256').write_text('e' * 64 + '\n')
        self.assertIn('not the file the windows check verified', self.check(1))

    def test_stale_sidecar(self):
        (self.draft / 'TakeoffPal-Setup.exe.sha256').write_text('0' * 64 + '  TakeoffPal-Setup.exe\n')
        self.freeze_candidate()
        self.assertIn('.sha256 on the draft does not match', self.check(1))

    def test_note_replaced_after_the_freeze_or_badly_signed(self):
        self.write_note(6, ('windows',), refreeze=False)
        self.assertIn('not the frozen candidate', self.check(1))
        self.write_note(5, ('windows',), key=Ed25519PrivateKey.generate())
        self.assertIn('not a valid signature', self.check(1))
        (self.draft / 'latest.json').write_bytes((self.draft / 'latest.json').read_bytes().replace(b'5', b'6', 1))
        self.freeze_candidate()
        self.check(1)

    def test_freeze(self):
        assets = [{'name': p.name, 'digest': f'sha256:{digest(p)}'} for p in self.draft.iterdir()]
        rel, out = self.root / 'release.json', self.root / 'frozen.json'
        rel.write_text(json.dumps({'isDraft': True, 'assets': assets}))
        self.assertEqual(run('freeze', rel, out).returncode, 0)
        self.assertEqual(len(json.loads(out.read_text())), 8)
        for bad in ({'isDraft': False, 'assets': assets}, {'isDraft': True, 'assets': assets[:-1]},
                    {'isDraft': True, 'assets': assets + [{'name': 'x', 'digest': 'sha256:' + 'a' * 64}]},
                    {'isDraft': True, 'assets': [dict(a, digest=None) for a in assets]}):
            rel.write_text(json.dumps(bad))
            self.assertEqual(run('freeze', rel, out).returncode, 1)

    def test_preflight_binding(self):
        good = {'id': 7, 'path': '.github/workflows/release-preflight.yml', 'event': 'workflow_dispatch',
                'head_branch': 'main', 'head_sha': SHA, 'status': 'completed', 'conclusion': 'success'}
        runfile = self.root / 'run.json'

        def bind(run_json, result=None):
            runfile.write_text(json.dumps(run_json))
            if result is not None:
                (self.root / 'result.json').write_text(json.dumps(result))
            target = self.root / 'result.json' if result is not None else self.cand / 'preflight-result.json'
            return run('preflight', runfile, target, self.cand / 'candidate.json', TAG, SHA).returncode

        self.assertEqual(bind(good), 0)
        for key, value in (('path', '.github/workflows/other.yml'), ('head_branch', 'feature'), ('head_sha', 'b' * 40),
                           ('conclusion', 'failure'), ('status', 'in_progress'), ('event', 'push')):
            with self.subTest(key):
                self.assertEqual(bind({**good, key: value}), 1)
        result = json.loads((self.cand / 'preflight-result.json').read_text())
        for key, value in (('result', 'fail'), ('tag', 'v5.2.0-b8d77e98'), ('releases_sha', 'b' * 40),
                           ('estimator_commit', '9212fa1f'), ('estimator_commit', 'b8d77e98' + '1' * 32),
                           ('assets', {**result['assets'], 'TakeoffPal-Setup.exe': 'e' * 64})):
            with self.subTest(key):
                self.assertEqual(bind(good, {**result, key: value}), 1)

    def test_digests_changed_between_check_and_publish(self):
        cand = json.loads((self.cand / 'candidate.json').read_text())
        assets = [{'name': n, 'digest': f'sha256:{d}'} for n, d in cand.items()]
        path = self.root / 'assets.json'

        def digests(release, state):
            path.write_text(json.dumps(release))
            return run('digests', self.cand / 'candidate.json', path, state).returncode

        self.assertEqual(digests({'isDraft': True, 'assets': assets}, 'draft'), 0)
        self.assertEqual(digests({'isDraft': False, 'assets': assets}, 'published'), 0)
        self.assertEqual(digests({'isDraft': False, 'assets': assets}, 'draft'), 1)
        swapped = [dict(a, digest='sha256:' + 'e' * 64) if a['name'] == 'latest.json' else a for a in assets]
        self.assertEqual(digests({'isDraft': True, 'assets': swapped}, 'draft'), 1)
        self.assertEqual(digests({'isDraft': True, 'assets': assets[:-1]}, 'draft'), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
