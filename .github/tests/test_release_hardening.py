"""Airgap, private RC draft channel, read-only test permissions, cryptographic update-note + mandatory
per-platform feed-stamp checks, pre-switch + post-switch rollback verification, Windows signing pin,
and restored Mac/Linux own-window checks.

  uv run --no-project --with pyyaml==6.0.2 --with cryptography==50.0.1 python -I .github/tests/test_release_hardening.py
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = {p.stem: yaml.safe_load(p.read_text(encoding='utf-8')) for p in (REPO / '.github/workflows').glob('*.yml')}
RAW = {p.stem: p.read_text(encoding='utf-8') for p in (REPO / '.github/workflows').glob('*.yml')}


class AirgapAndChannelTests(unittest.TestCase):
    def test_only_ship_publish_and_rollback_use_ship_environment(self):
        ship_env_jobs = []
        for name, wf in WORKFLOWS.items():
            for job_id, job in (wf.get('jobs') or {}).items():
                if job.get('environment') == 'ship':
                    ship_env_jobs.append(f'{name}:{job_id}')
        self.assertEqual(sorted(ship_env_jobs), ['rollback:rollback', 'ship:publish'])

    def test_only_ship_publish_references_releases_deploy_key(self):
        holders = [name for name, wf in WORKFLOWS.items() if 'RELEASES_DEPLOY_KEY' in json.dumps(wf)]
        self.assertEqual(holders, ['ship'])
        for job_id in ('stage', 'pin-evidence', 'check', 'approval-brief'):
            self.assertNotIn('RELEASES_DEPLOY_KEY', json.dumps(WORKFLOWS['ship']['jobs'][job_id]))

    def test_preflight_verify_check_pin_and_brief_have_read_only_contents_permission(self):
        self.assertEqual(WORKFLOWS['install-test']['jobs']['stage']['permissions'], {'contents': 'write'})
        self.assertEqual(WORKFLOWS['install-test']['jobs']['install']['permissions'], {'contents': 'read'})
        self.assertEqual(WORKFLOWS['prerelease']['jobs']['stage']['permissions'], {'contents': 'write'})
        self.assertEqual(WORKFLOWS['prerelease']['jobs']['pin-evidence']['permissions'], {'contents': 'read'})
        self.assertEqual(WORKFLOWS['prerelease']['jobs']['verify']['permissions'], {'contents': 'read'})
        self.assertEqual(WORKFLOWS['ship']['jobs']['stage']['permissions'], {'contents': 'write'})
        self.assertEqual(WORKFLOWS['ship']['jobs']['pin-evidence']['permissions'], {'contents': 'read'})
        self.assertEqual(WORKFLOWS['ship']['jobs']['check']['permissions'], {'contents': 'read'})
        self.assertEqual(WORKFLOWS['ship']['jobs']['approval-brief']['permissions'], {'contents': 'read'})

    def test_install_test_and_ship_run_shared_launcher_check_and_encrypt_proof(self):
        for wf_name in ('install-test', 'ship'):
            self.assertIn('bash .github/check-launcher.sh', RAW[wf_name])
            self.assertIn('proof-encrypted-${{ matrix.os }}', RAW[wf_name])
            self.assertNotIn('name: proof-${{ matrix.os }}', RAW[wf_name])

    def test_ship_stage_distinguishes_absent_prior_note_from_failed_read(self):
        self.assertIn('has_prev_note=', RAW['ship'])
        self.assertNotIn('releases/download/$latest/latest.json" 2>/dev/null', RAW['ship'])

    def test_prerelease_channel_stays_private_draft_and_never_publishes(self):
        pre = WORKFLOWS['prerelease']
        self.assertEqual(pre['jobs']['verify']['environment'], 'build')
        self.assertNotIn('environment', pre['jobs']['create-rc-draft'])
        raw = RAW['prerelease']
        self.assertNotIn('RELEASES_DEPLOY_KEY', json.dumps(pre))
        self.assertIn('--draft --prerelease=false', raw)
        self.assertNotIn('--prerelease --latest=false', raw)
        self.assertIn('public_count_before', raw)
        self.assertIn('public_count_after', raw)

    def test_windows_sign_pins_audited_combo_estimator_nsi(self):
        self.assertEqual(
            WORKFLOWS['windows-sign']['env']['ESTIMATOR_NSI_SHA256'],
            '0c9a22ea0b4c3e11ca181a88c6cd158c14735f06e8684ce98ae516e91aee068e',
        )

    def test_sign_e2e_helper_generates_key_and_signs_record(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            key_file = root / 'tester.key'
            rec_file = root / 'macos.json'
            rec_file.write_text('{"ok": true}\n')
            r1 = subprocess.run([sys.executable, '-I', str(REPO / '.github/sign-e2e.py'), 'key', str(key_file)],
                                capture_output=True, text=True, check=True)
            pub_b64 = json.loads(r1.stdout)['public_key']
            subprocess.run([sys.executable, '-I', str(REPO / '.github/sign-e2e.py'), 'sign', str(rec_file), '--key', str(key_file)],
                           capture_output=True, text=True, check=True)
            sig = base64.b64decode((root / 'macos.json.sig').read_text().strip())
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(sig, rec_file.read_bytes())

    def test_no_unmeasured_30_second_rollback_claim(self):
        self.assertNotIn('30 second', RAW['rollback'].lower())
        self.assertNotIn('30s', RAW['rollback'].lower())


class UpdateNoteCryptoTests(unittest.TestCase):
    COMMIT = 'c' * 40

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.key = Ed25519PrivateKey.generate()
        self.pub_b64 = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        self.win = self.assets / 'TakeoffPal-Setup.exe'
        self.win.write_bytes(b'signed windows setup bytes')
        self.mac = self.assets / 'TakeoffPal-Mac-arm64.dmg'
        self.mac.write_bytes(b'signed mac dmg bytes')
        self.policy_path = self.root / 'signing-policy.json'
        self.write_policy()
        self.win_feed = self.root / 'win-feed.json'
        self.win_feed.write_text(json.dumps({
            'url': 'https://github.com/o/r/releases/latest/download/latest.json',
            'public_key': self.pub_b64,
            'sequence': 12,
        }))

    def tearDown(self):
        self.temp.cleanup()

    def write_policy(self, mac='optional', pub_b64=None):
        self.policy_path.write_text(json.dumps({
            'windows': 'optional',
            'mac': mac,
            'apple_team_id': '',
            'signer': 'TakeoffPal LLC',
            'update_public_key': self.pub_b64 if pub_b64 is None else pub_b64,
        }))

    def valid_note(self, **override) -> dict:
        win_bytes = self.win.read_bytes()
        note = {
            'sequence': 12,
            'windows': {
                'commit': self.COMMIT,
                'url': 'https://github.com/o/r/releases/download/v5.3.0/TakeoffPal-Setup.exe',
                'bytes': len(win_bytes),
                'sha256': hashlib.sha256(win_bytes).hexdigest(),
            },
        }
        note.update(override)
        return note

    def run_check(self, note: dict, *, sign_key=None, bad_sig=None, extra_args=()):
        raw = (json.dumps(note, indent=2) + '\n').encode('utf-8')
        note_path = self.root / 'latest.json'
        sig_path = self.root / 'latest.json.sig'
        note_path.write_bytes(raw)
        if bad_sig is not None:
            sig_path.write_text(bad_sig)
        else:
            signer = sign_key or self.key
            sig_path.write_text(base64.b64encode(signer.sign(raw)).decode() + '\n')
        return subprocess.run([
            sys.executable, '-I', str(REPO / '.github/check-update-note.py'),
            '--note', str(note_path), '--sig', str(sig_path),
            '--policy', str(self.policy_path), '--repo', 'o/r', '--tag', 'v5.3.0',
            '--commit', self.COMMIT, '--assets-dir', str(self.assets),
            *extra_args,
        ], capture_output=True, text=True)

    def test_valid_signed_note_requires_matching_stamped_feed(self):
        note = self.valid_note(rollout={
            'start_utc': '2026-12-16T18:00:00Z',
            'stages': [{'hours': 0, 'percent': 10}, {'hours': 24, 'percent': 50}, {'hours': 72, 'percent': 100}],
        })
        # Missing stamped feed MUST fail (prevents orphaning auto-updated users!)
        res = self.run_check(note, extra_args=('--min-sequence', '11'))
        self.assertEqual(res.returncode, 1)
        self.assertIn('no stamped app/update-feed.json', res.stdout + res.stderr)
        # With matching Windows stamped feed -> passes!
        res = self.run_check(note, extra_args=('--min-sequence', '11', '--stamped-feed', f'windows={self.win_feed}'))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        # Mac named in note with mac policy required, but missing Mac stamp -> fails!
        self.write_policy(mac='required')
        mac_bytes = self.mac.read_bytes()
        with_mac = self.valid_note(mac={
            'commit': self.COMMIT,
            'url': 'https://github.com/o/r/releases/download/v5.3.0/TakeoffPal-Mac-arm64.dmg',
            'bytes': len(mac_bytes),
            'sha256': hashlib.sha256(mac_bytes).hexdigest(),
        })
        res = self.run_check(with_mac, extra_args=('--stamped-feed', f'windows={self.win_feed}'))
        self.assertEqual(res.returncode, 1)
        self.assertIn('tested mac build has no stamped app/update-feed.json', res.stdout + res.stderr)

    def test_invalid_signature_wrong_key_missing_commit_and_wrong_bytes_are_refused(self):
        note = self.valid_note()
        stamp_arg = ('--stamped-feed', f'windows={self.win_feed}')
        res = self.run_check(note, bad_sig=base64.b64encode(b'\x00' * 64).decode(), extra_args=stamp_arg)
        self.assertEqual(res.returncode, 1)
        self.assertIn('Ed25519 signature verification', res.stdout + res.stderr)
        res = self.run_check(note, sign_key=Ed25519PrivateKey.generate(), extra_args=stamp_arg)
        self.assertEqual(res.returncode, 1)
        no_commit = self.valid_note()
        del no_commit['windows']['commit']
        self.assertEqual(self.run_check(no_commit, extra_args=stamp_arg).returncode, 1)
        bad_bytes = self.valid_note()
        bad_bytes['windows']['bytes'] = 99999
        self.assertEqual(self.run_check(bad_bytes, extra_args=stamp_arg).returncode, 1)
        self.assertEqual(self.run_check(note, extra_args=('--min-sequence', '12', *stamp_arg)).returncode, 1)


class RollbackWorkflowTests(unittest.TestCase):
    VERIFY_STEP = WORKFLOWS['rollback']['jobs']['rollback']['steps'][0]['run']
    SWITCH_STEP = WORKFLOWS['rollback']['jobs']['rollback']['steps'][1]['run']

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'bin').mkdir()
        self.blobs = self.root / 'blobs'
        self.blobs.mkdir()
        asset_names = (
            'TakeoffPal-Setup.exe',
            'TakeoffPal-Mac-arm64.dmg',
            'TakeoffPal-Linux-x86_64.AppImage',
            'TakeoffPal-Linux-x86_64.tar.gz',
        )
        assets_meta = []
        for name in asset_names:
            content = f'v5.2.0-bytes-{name}'.encode()
            (self.blobs / name).write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            assets_meta.append({'name': name, 'digest': f'sha256:{digest}'})
            if not name.endswith('.tar.gz'):
                side = f'{digest}  {name}\n'.encode()
                (self.blobs / f'{name}.sha256').write_bytes(side)
                assets_meta.append({'name': f'{name}.sha256', 'digest': f'sha256:{hashlib.sha256(side).hexdigest()}'})

        self.state = self.root / 'state.json'
        self.state.write_text(json.dumps({
            'latest': 'v5.3.0',
            'fail_latest_lookup': False,
            'served_tag_override': '',
            'corrupt_pre_asset': '',
            'corrupt_post_asset': '',
            'releases': {
                'v5.2.0': {'tagName': 'v5.2.0', 'isDraft': False, 'isPrerelease': False, 'assets': assets_meta},
                'v5.3.0': {'tagName': 'v5.3.0', 'isDraft': False, 'isPrerelease': False, 'assets': assets_meta},
                'v5.4.0': {'tagName': 'v5.4.0', 'isDraft': False, 'isPrerelease': False, 'assets': assets_meta},
                'v5.1.0': {'tagName': 'v5.1.0', 'isDraft': False, 'isPrerelease': True, 'assets': assets_meta},
                'v5.0.9': {'tagName': 'v5.0.9', 'isDraft': True, 'isPrerelease': False, 'assets': assets_meta},
            },
        }))
        gh = self.root / 'bin/gh'
        gh.write_text(f'''#!{sys.executable}
import json, shutil, sys
from pathlib import Path
state = json.loads(Path({str(self.state)!r}).read_text())
blobs = Path({str(self.blobs)!r})
args = sys.argv[1:]
if args[0] == 'release' and args[1] == 'view':
    is_latest_query = not (len(args) > 2 and not args[2].startswith('-'))
    if is_latest_query and state.get('fail_latest_lookup'):
        sys.exit(1)
    tag = state['latest'] if is_latest_query else args[2]
    if tag not in state['releases']:
        sys.exit(1)
    if '--jq' in args and '.tagName' in args:
        print(tag)
    else:
        print(json.dumps(state['releases'][tag]))
elif args[0] == 'release' and args[1] == 'download':
    dest = Path(args[args.index('-D') + 1])
    dest.mkdir(parents=True, exist_ok=True)
    for i, a in enumerate(args):
        if a == '-p':
            name = args[i + 1]
            shutil.copyfile(blobs / name, dest / name)
elif args[0] == 'release' and args[1] == 'edit':
    tag = args[2]
    if '--latest' in args:
        state['latest'] = tag
        Path({str(self.state)!r}).write_text(json.dumps(state))
else:
    sys.exit(2)
''')
        gh.chmod(0o755)

        curl = self.root / 'bin/curl'
        curl.write_text(f'''#!{sys.executable}
import json, sys
from pathlib import Path
state = json.loads(Path({str(self.state)!r}).read_text())
blobs = Path({str(self.blobs)!r})
args = sys.argv[1:]
url = args[-1]
asset = url.rsplit('/', 1)[-1]
served_tag = state.get('served_tag_override') or state['latest']
if '-sSI' in args:
    print('HTTP/2 302')
    print(f'location: https://github.com/Timothy-design77/takeoffpal-releases/releases/download/{{served_tag}}/{{asset}}')
else:
    out = Path(args[args.index('-o') + 1])
    is_pre = '/releases/download/' in url
    corrupt = (is_pre and state.get('corrupt_pre_asset') == asset) or ((not is_pre) and state.get('corrupt_post_asset') == asset)
    data = b'CORRUPTED' if corrupt else (blobs / asset).read_bytes()
    out.write_bytes(data)
    print('200', end='')
''')
        curl.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def run_rollback(self, target_tag: str, reason: str = 'critical regression'):
        gh_out = self.root / 'gh_output'
        gh_out.write_text('')
        summary = self.root / 'summary.md'
        summary.write_text('')
        env = {
            **os.environ,
            'PATH': f'{self.root / "bin"}{os.pathsep}{os.environ["PATH"]}',
            'GITHUB_REPOSITORY': 'Timothy-design77/takeoffpal-releases',
            'GITHUB_OUTPUT': str(gh_out),
            'GITHUB_STEP_SUMMARY': str(summary),
            'RUNNER_TEMP': str(self.root / 'tmp'),
            'TARGET_TAG': target_tag,
            'REASON': reason,
        }
        v = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', self.VERIFY_STEP], env=env, capture_output=True, text=True)
        if v.returncode != 0:
            return v.returncode, v.stdout + v.stderr, ''
        prev = dict(line.split('=', 1) for line in gh_out.read_text().splitlines() if '=' in line).get('previous_latest', '')
        s = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', self.SWITCH_STEP],
                           env={**env, 'PREVIOUS_LATEST': prev}, capture_output=True, text=True)
        return s.returncode, s.stdout + s.stderr, summary.read_text()

    def test_valid_rollback_verifies_pre_and_post_switch(self):
        code, out, summary = self.run_rollback('v5.2.0', 'Mac crash on startup')
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(self.state.read_text())['latest'], 'v5.2.0')
        self.assertIn('Latest restored to `v5.2.0`', summary)

    def test_pre_switch_corruption_aborts_without_changing_latest(self):
        st = json.loads(self.state.read_text())
        st['corrupt_pre_asset'] = 'TakeoffPal-Setup.exe'
        self.state.write_text(json.dumps(st))
        code, out, _ = self.run_rollback('v5.2.0', 'pre-switch corrupt test')
        self.assertNotEqual(code, 0)
        self.assertIn('Pre-switch TakeoffPal-Setup.exe SHA-256', out)
        # Critical: Latest MUST remain untouched!
        self.assertEqual(json.loads(self.state.read_text())['latest'], 'v5.3.0')

    def test_newer_target_and_failed_latest_lookup_refused_without_changing_latest(self):
        code, out, _ = self.run_rollback('v5.4.0', 'attempt forward jump via rollback')
        self.assertEqual(code, 1)
        self.assertIn('must be strictly older than current Latest', out)
        self.assertEqual(json.loads(self.state.read_text())['latest'], 'v5.3.0')

        st = json.loads(self.state.read_text())
        st['fail_latest_lookup'] = True
        self.state.write_text(json.dumps(st))
        code, _, _ = self.run_rollback('v5.2.0', 'failed latest lookup')
        self.assertNotEqual(code, 0)
        self.assertEqual(json.loads(self.state.read_text())['latest'], 'v5.3.0')

    def test_post_switch_bad_redirect_or_corrupt_served_bytes_refused(self):
        st = json.loads(self.state.read_text())
        st['served_tag_override'] = 'v5.3.0'
        self.state.write_text(json.dumps(st))
        code, out, _ = self.run_rollback('v5.2.0', 'bad redirect test')
        self.assertNotEqual(code, 0)
        self.assertIn('redirected to', out)

        st['latest'] = 'v5.3.0'
        st['served_tag_override'] = ''
        st['corrupt_post_asset'] = 'TakeoffPal-Setup.exe'
        self.state.write_text(json.dumps(st))
        code, out, _ = self.run_rollback('v5.2.0', 'post-switch corrupt digest test')
        self.assertNotEqual(code, 0)
        self.assertIn('Restored TakeoffPal-Setup.exe SHA-256', out)

    def test_invalid_rollback_targets_are_refused(self):
        for bad_tag, reason, expected_msg in (
            ('rc-v5.2.0-1', 'x', 'target_tag must be vX.Y.Z'),
            ('v5.2.0', '   ', 'reason must not be blank'),
            ('v5.3.0', 'x', 'already Latest'),
            ('v5.0.9', 'x', 'published production release'),
            ('v5.1.0', 'x', 'published production release'),
        ):
            code, out, _ = self.run_rollback(bad_tag, reason)
            self.assertEqual(code, 1, f'{bad_tag}: expected failure, got {out}')
            self.assertIn(expected_msg, out)


class FixtureAndOwnWindowTests(unittest.TestCase):
    def test_mixed_trade_fixture_has_three_disciplines(self):
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / 'mixed.pdf'
            res = subprocess.run([sys.executable, str(REPO / 'e2e/make_mixed_fixture.py'), str(pdf)],
                                 capture_output=True, text=True, check=True)
            data = pdf.read_bytes()
            self.assertTrue(data.startswith(b'%PDF-1.4\n'))
            self.assertIn(b'/Count 3', data)
            for sheet in (b'A1.1 ARCHITECTURAL FLOOR PLAN', b'E1.1 ELECTRICAL POWER PLAN', b'M1.1 MECHANICAL PLAN'):
                self.assertIn(sheet, data)
            self.assertIn(str(pdf), res.stdout)

    def test_mac_regression_checks_are_present(self):
        mac_src = (REPO / '.github/own-window/mac.py').read_text(encoding='utf-8')
        for marker in ('def starts(', 'def check_models(', "check_models(win, 'no job')", 'def settings(', 'def exercise('):
            self.assertIn(marker, mac_src)

    def test_linux_keeps_4_launches_and_requires_fresh_session_start(self):
        linux_src = (REPO / '.github/own-window/linux.py').read_text(encoding='utf-8')
        self.assertIn('starts_before_relaunch = session_starts()', linux_src)
        self.assertIn('page_started(3, previous_starts=0, minimum=1)', linux_src)
        self.assertIn('page_started(4, previous_starts=starts_before_relaunch, minimum=2)', linux_src)
        self.assertIn('needed = max(previous_starts + 1, minimum)', linux_src)


if __name__ == '__main__':
    unittest.main(verbosity=2)
