"""Ship's hardened E2E record step (exact bash from ship.yml -> check-e2e-record.py) and publish's
recheck + approval-manifest binding + required private RC draft cross-check; Linux or macOS, no secrets.

  uv run --no-project --with pyyaml==6.0.2 --with pillow==13.0.0 --with cryptography==50.0.1 \
    python -I .github/tests/test_e2e_record.py
"""
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PIL import Image
import yaml

REPO = Path(__file__).resolve().parents[2]
SHIP = yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())
STEP_NAME = "Fresh-install E2E record - a front-end change needs a real person's passing record for this platform"
BODY = next(s for s in SHIP['jobs']['check']['steps'] if s.get('name') == STEP_NAME)['run']
DESKTOP_STEPS = [
    'download', 'install_open', 'unlock_and_signin', 'mixed_takeoff', 'failed_start_retry',
    'copy_paste', 'bug_report', 'save_quit_reopen', 'upgrade_from_previous', 'rollback',
]
MAC_STEPS = DESKTOP_STEPS + ['wheel_trackpad']


def make_real_png(seed: str, width: int = 64, height: int = 64) -> bytes:
    """Create a genuine Pillow-decodable RGB PNG (>= 64x64) with unique pixel data per seed."""
    digest = hashlib.sha256(seed.encode()).digest()
    img = Image.new('RGB', (width, height))
    pixels = [((digest[0] + x + y) % 256, (digest[1] + y * 3) % 256, (digest[2] + digest[(x + y) % 32]) % 256)
              for y in range(height) for x in range(width)]
    img.putdata(pixels)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def make_corrupt_no_dqt_jpeg(seed: str) -> bytes:
    """Create a real 64x64 JPEG then strip its DQT (0xFFDB) quantization tables (header valid, pixel decode fails)."""
    digest = hashlib.sha256(seed.encode()).digest()
    img = Image.new('RGB', (64, 64), (digest[0], digest[1], digest[2]))
    buf = io.BytesIO()
    img.save(buf, format='JPEG')
    data = buf.getvalue()
    out = bytearray(data[:2])
    pos = 2
    while pos + 2 <= len(data):
        if data[pos] != 0xff:
            out.extend(data[pos:])
            break
        marker = data[pos + 1]
        if marker == 0xda:  # SOS -> keep rest verbatim
            out.extend(data[pos:])
            break
        seg_len = int.from_bytes(data[pos + 2:pos + 4], 'big')
        if marker != 0xdb:  # strip DQT quantization tables!
            out.extend(data[pos:pos + 2 + seg_len])
        pos += 2 + seg_len
    return bytes(out)


def sign_file(path: Path, key: Ed25519PrivateKey) -> Path:
    sig_path = path.with_suffix(path.suffix + '.sig')
    sig_path.write_text(base64.b64encode(key.sign(path.read_bytes())).decode() + '\n', encoding='utf-8')
    return sig_path


class E2ERecord(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'in').mkdir()
        (self.root / 'verified').mkdir()
        self.installer = self.root / 'in/TakeoffPal-Mac-arm64.dmg'
        self.installer.write_bytes(b'the dmg being published')
        self.checkout = self.root / 'checkout'
        (self.checkout / '.github').mkdir(parents=True)
        shutil.copy(REPO / '.github/check-e2e-record.py', self.checkout / '.github')

        self._seq = 0
        self.tester_key = Ed25519PrivateKey.generate()
        self.reviewer_key = Ed25519PrivateKey.generate()
        self.write_policy()

        self.git('init', '-q')
        (self.root / 'estimator/pyproject.toml').write_text('[project]\nversion = "5.2.0"\n')
        self.git('add', 'pyproject.toml')
        self.git('commit', '-q', '-m', 'last Latest')
        self.prev = self.git('rev-parse', 'HEAD')

    def tearDown(self):
        self.temp.cleanup()

    def write_policy(self, *, tester_keys=None, reviewer_keys=None):
        tpub = base64.b64encode(self.tester_key.public_key().public_bytes_raw()).decode()
        rpub = base64.b64encode(self.reviewer_key.public_key().public_bytes_raw()).decode()
        policy = {
            'windows': 'optional',
            'mac': 'optional',
            'apple_team_id': '',
            'signer': 'TakeoffPal LLC',
            'update_public_key': tpub,
            'e2e_tester_keys': {'mac-tart-e2e-agent': tpub} if tester_keys is None else tester_keys,
            'human_reviewer_keys': {'Timothy-design77': rpub} if reviewer_keys is None else reviewer_keys,
        }
        (self.checkout / '.github/signing-policy.json').write_text(json.dumps(policy, indent=2) + '\n')

    def git(self, *args, author_name='Timothy', author_email='tim@example.com'):
        est = self.root / 'estimator'
        est.mkdir(exist_ok=True)
        env = {**os.environ, 'GIT_AUTHOR_NAME': author_name, 'GIT_AUTHOR_EMAIL': author_email,
               'GIT_COMMITTER_NAME': author_name, 'GIT_COMMITTER_EMAIL': author_email}
        return subprocess.run(['git', '-C', str(est), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def change(self, *paths, version='5.3.0'):
        (self.root / 'estimator/pyproject.toml').write_text(f'[project]\nversion = "{version}"\n')
        self.git('add', 'pyproject.toml')
        for path in paths:
            f = self.root / 'estimator' / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text('changed')
            self.git('add', path)
        self.git('commit', '-q', '-m', f'build {version}')
        return self.git('rev-parse', 'HEAD')

    def make_steps(self, folder: Path, platform: str):
        names = MAC_STEPS if platform == 'macos' else DESKTOP_STEPS
        steps = {}
        fresh_hex = hashlib.sha256(f'{platform}:fresh'.encode()).hexdigest()[:16]
        upgrade_hex = hashlib.sha256(f'{platform}:upgrade'.encode()).hexdigest()[:16]
        for name in names:
            shot = f'{platform}-{name}.png'
            raw = make_real_png(f'{platform}:{name}')
            (folder / shot).write_bytes(raw)
            entry = {'result': 'pass', 'screenshot': shot, 'screenshot_sha256': hashlib.sha256(raw).hexdigest()}
            if name == 'unlock_and_signin':
                entry['ai_provider'] = 'chatgpt'
            elif name == 'mixed_takeoff':
                entry.update({
                    'mixed_trade_pdf': True,
                    'non_e_sheet_included': True,
                    'real_file_picker_other_folder': True,
                    'sheets_total': 3,
                    'ai_marks_placed': 4,
                })
            elif name == 'copy_paste':
                entry['right_click_paste'] = True
            elif name == 'bug_report':
                intake_shot = f'{platform}-intake-fresh.png'
                intake_raw = make_real_png(f'{platform}:intake-fresh')
                (folder / intake_shot).write_bytes(intake_raw)
                entry.update({
                    'intake_blob_path': f'reports/20261216-142000-{fresh_hex}.zip',
                    'report_http_status': 201,
                    'report_received_at': '2026-12-16T14:20:05Z',
                    'server_receipt_confirmed': True,
                    'intake_evidence_screenshot': intake_shot,
                    'intake_evidence_screenshot_sha256': hashlib.sha256(intake_raw).hexdigest(),
                })
            elif name == 'upgrade_from_previous':
                intake_shot = f'{platform}-intake-upgrade.png'
                intake_raw = make_real_png(f'{platform}:intake-upgrade')
                (folder / intake_shot).write_bytes(intake_raw)
                entry.update({
                    'upgraded_from': '5.2.0',
                    'upgraded_to': '5.3.0',
                    'intake_blob_path': f'reports/20261216-144000-{upgrade_hex}.zip',
                    'report_http_status': 201,
                    'report_received_at': '2026-12-16T14:40:02Z',
                    'server_receipt_confirmed': True,
                    'intake_evidence_screenshot': intake_shot,
                    'intake_evidence_screenshot_sha256': hashlib.sha256(intake_raw).hexdigest(),
                })
            steps[name] = entry
        return steps

    def write_signoff(self, folder: Path, commit: str, rc_tag: str = 'rc-v5.3.0-1', *, sign_key=None, commit_it=True, **override):
        self._seq += 1
        sha = hashlib.sha256(self.installer.read_bytes()).hexdigest()
        signoff = {
            'rc_tag': rc_tag,
            'estimator_commit': commit,
            'installer_sha256': {'windows': sha, 'macos': sha, 'linux': sha},
            'reviewer': 'Timothy-design77',
            'result': 'pass',
            'date': '2026-12-16',
            'notes': f'Verified RC draft on Windows and macOS (rev {self._seq}).',
        }
        signoff.update(override)
        p = folder / 'human-signoff.json'
        p.write_text(json.dumps(signoff, indent=2) + '\n')
        sign_file(p, sign_key or self.reviewer_key)
        if commit_it:
            self.git('add', 'e2e/v5.3.0/human-signoff.json', 'e2e/v5.3.0/human-signoff.json.sig')
            self.git('commit', '-q', '--allow-empty', '-m', 'human RC sign-off')
        return signoff

    def record(
        self,
        commit: str,
        platform: str = 'macos',
        *,
        include_signoff: bool = True,
        signoff_override=None,
        sign_key=None,
        signoff_key=None,
        commit_e2e: bool = True,
        same_commit_signoff: bool = False,
        **override,
    ):
        folder = self.root / 'estimator/e2e/v5.3.0'
        folder.mkdir(parents=True, exist_ok=True)
        self._seq += 1
        steps = self.make_steps(folder, platform)
        record = {
            'installer_sha256': hashlib.sha256(self.installer.read_bytes()).hexdigest(),
            'estimator_commit': commit,
            'previous_version': '5.2.0',
            'fresh_install': True,
            'used_workarounds': False,
            'result': 'pass',
            'builder': 'github-build-yml',
            'tester': 'mac-tart-e2e-agent',
            'machine': f'MacBook Air Tart VM (run {self._seq})',
            'date': '2026-12-16',
            'steps': steps,
        }
        record.update(override)
        rec_path = folder / f'{platform}.json'
        rec_path.write_text(json.dumps(record, indent=2) + '\n')
        sign_file(rec_path, sign_key or self.tester_key)
        if include_signoff and same_commit_signoff:
            self.write_signoff(folder, commit, sign_key=signoff_key, commit_it=False, **(signoff_override or {}))
        if commit_e2e:
            self.git('add', 'e2e/v5.3.0')
            self.git('commit', '-q', '--allow-empty', '-m', f'VM E2E record for {platform}')
        if include_signoff and not same_commit_signoff:
            self.write_signoff(folder, commit, sign_key=signoff_key, commit_it=commit_e2e, **(signoff_override or {}))
        elif not include_signoff:
            (folder / 'human-signoff.json').unlink(missing_ok=True)
            (folder / 'human-signoff.json.sig').unlink(missing_ok=True)
            if commit_e2e:
                self.git('add', '-A', 'e2e/v5.3.0')
                self.git('commit', '-q', '--allow-empty', '-m', 'remove signoff')
        return folder, record

    def ship(self, label, expected, new, prev=None, prev_tag='v5.2.0', rc_tag='rc-v5.3.0-1', runner_os='macOS', manifest_version='5.3.0'):
        prev_file = self.root / 'prev'
        prev_file.unlink(missing_ok=True)
        if prev != '':
            prev_file.write_text((self.prev if prev is None else prev) + '\n')
        prev_tag_file = self.root / 'prev_tag'
        prev_tag_file.unlink(missing_ok=True)
        if prev_tag:
            prev_tag_file.write_text(prev_tag + '\n')
        shutil.rmtree(self.root / 'gate', ignore_errors=True)
        if new is not None:
            build = self.root / 'gate/squashfs-root'
            build.mkdir(parents=True)
            (build / 'build-manifest.json').write_text(json.dumps({'source_commit': new, 'version': manifest_version, 'files': {}}))
        env = {**os.environ, 'TAG': 'v5.3.0', 'RC_TAG': rc_tag, 'RUNNER_OS': runner_os, 'RUNNER_TEMP': str(self.root),
               'PYTHON': sys.executable, 'E2E_PYTHON': sys.executable, 'INSTALLER': self.installer.name}
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', BODY], cwd=self.checkout, env=env,
                                capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_complete_authenticated_record_passes_and_writes_public_safe_summary(self):
        new = self.change('frontend/src/App.tsx')
        _, rec = self.record(new, 'macos')
        out = self.ship('complete signed & git-tracked macOS record + signoff: passes', 0, new, runner_os='macOS')
        self.assertIn('passed every required check', out)
        summary = (self.root / 'verified/e2e-summary.md').read_text()
        self.assertIn('macos (v5.3.0) — PASS', summary)
        self.assertNotIn('mac-tart-e2e-agent', summary)
        self.assertNotIn('MacBook Air Tart VM', summary)
        self.assertNotIn('Timothy-design77', summary)
        self.assertNotIn(rec['steps']['bug_report']['intake_blob_path'], summary)
        self.record(new, 'windows')
        self.ship('complete Windows record: passes', 0, new, runner_os='Windows')
        self.record(new, 'linux')
        self.ship('complete Linux record: passes', 0, new, runner_os='Linux')

    def test_2_error_messages_redact_private_identities_and_intake_paths(self):
        new = self.change('frontend/src/App.tsx')
        _, rec = self.record(new)
        steps = rec['steps']
        secret_blob = 'reports/20261216-142000-cafebabe12345678.zip'
        self.record(
            new,
            tester='SECRET_TESTER_999_ubuntu-latest',
            machine='SECRET_MACHINE_999_hosted runner',
            signoff_override={'reviewer': 'SECRET_REVIEWER_999'},
            steps={
                **steps,
                'bug_report': {**steps['bug_report'], 'intake_blob_path': secret_blob},
                'upgrade_from_previous': {**steps['upgrade_from_previous'], 'intake_blob_path': secret_blob},
            },
        )
        out = self.ship('failing record with private values: refused cleanly with redaction', 1, new)
        for secret in ('SECRET_TESTER_999', 'SECRET_MACHINE_999', 'SECRET_REVIEWER_999', secret_blob, 'cafebabe12345678'):
            self.assertNotIn(secret, out, f'private value leaked in public Actions error output: {secret}')

    def test_3_corrupt_stripped_dqt_jpeg_and_fake_png_stubs_are_refused(self):
        new = self.change('frontend/src/App.tsx')
        folder, rec = self.record(new)
        steps = rec['steps']
        # Exact re-review attack: valid JPEG header/SOF/EOI with DQT quantization tables stripped!
        bad_jpg = make_corrupt_no_dqt_jpeg('corrupt-jpeg')
        (folder / 'macos-download.jpg').write_bytes(bad_jpg)
        self.record(new, steps={
            **steps,
            'download': {'result': 'pass', 'screenshot': 'macos-download.jpg', 'screenshot_sha256': hashlib.sha256(bad_jpg).hexdigest()},
        })
        self.assertIn('failed full PNG/JPEG/WebP pixel decode', self.ship('stripped-DQT corrupt JPEG: refused', 1, new))

        # 40-byte PNG stub
        stub = b'\x89PNG\r\n\x1a\n' + hashlib.sha256(b'stub').digest()
        (folder / 'macos-download-stub.png').write_bytes(stub)
        self.record(new, steps={
            **steps,
            'download': {'result': 'pass', 'screenshot': 'macos-download-stub.png', 'screenshot_sha256': hashlib.sha256(stub).hexdigest()},
        })
        self.assertIn('failed full PNG/JPEG/WebP pixel decode', self.ship('40-byte PNG stub: refused', 1, new))

        # Swapped image bytes after signing (screenshot_sha256 mismatch)
        folder, _ = self.record(new)
        (folder / 'macos-download.png').write_bytes(make_real_png('swapped-after-sign'))
        self.git('add', 'e2e/v5.3.0/macos-download.png')
        self.git('commit', '-q', '-m', 'swap shot without resigning')
        self.assertIn('screenshot_sha256', self.ship('swapped screenshot after signing: refused', 1, new))

    def test_4_cryptographic_auth_and_git_provenance_enforced(self):
        new = self.change('frontend/src/App.tsx')
        self.record(new)
        # Empty signing-policy key maps MUST fail closed!
        self.write_policy(tester_keys={}, reviewer_keys={})
        self.assertIn('must configure at least one authorized Ed25519 public key', self.ship('empty policy keys: refused', 1, new))
        # Overlapping key material between tester and reviewer MUST fail closed!
        same_pub = base64.b64encode(self.tester_key.public_key().public_bytes_raw()).decode()
        self.write_policy(tester_keys={'mac-tart-e2e-agent': same_pub}, reviewer_keys={'Timothy-design77': same_pub})
        self.assertIn('must not share a public key', self.ship('shared tester/reviewer key: refused', 1, new))
        self.write_policy()

        # Tester signing human-signoff (wrong key) -> REFUSED
        self.record(new, signoff_key=self.tester_key)
        self.assertIn('failed Ed25519 verification', self.ship('human-signoff signed by tester key: refused', 1, new))
        # Reviewer signing VM E2E record (wrong key) -> REFUSED
        self.record(new, sign_key=self.reviewer_key)
        self.assertIn('failed Ed25519 verification', self.ship('VM record signed by reviewer key: refused', 1, new))
        # Human sign-off committed in the SAME commit as VM E2E -> REFUSED
        self.record(new, same_commit_signoff=True)
        self.assertIn('must be committed separately from automated VM E2E', self.ship('same-commit E2E and signoff: refused', 1, new))
        # Untracked / dirty in-memory file -> REFUSED
        self.record(new, commit_e2e=False)
        self.assertIn('must be git-tracked and clean', self.ship('untracked/in-memory E2E record: refused', 1, new))

    def test_5_packaged_version_restored_e2e_checks_and_real_intake_contract(self):
        # Packaged version 5.2.1 vs requested tag v5.3.0 -> REFUSED
        old_ver_commit = self.change('src/app.py', version='5.2.1')
        self.record(old_ver_commit)
        self.assertIn("packaged app version '5.2.1' does not match target tag 'v5.3.0'",
                      self.ship('packaged 5.2.1 tagged as v5.3.0: refused', 1, old_ver_commit, manifest_version='5.2.1'))

        new = self.change('frontend/src/App.tsx', version='5.3.0')
        _, rec = self.record(new)
        steps = rec['steps']
        # Restored base E2E checks: right-click paste & real file picker from another folder
        self.record(new, steps={**steps, 'copy_paste': {**steps['copy_paste'], 'right_click_paste': False}})
        self.assertIn('right_click_paste: true', self.ship('missing right-click paste: refused', 1, new))
        self.record(new, steps={**steps, 'mixed_takeoff': {**steps['mixed_takeoff'], 'real_file_picker_other_folder': False}})
        self.assertIn('real_file_picker_other_folder: true', self.ship('missing OS file picker other folder: refused', 1, new))

        # Real site/api/report.py contract: HTTP 201 only, matching blob timestamp, intake screenshot required
        self.record(new, steps={**steps, 'bug_report': {**steps['bug_report'], 'report_http_status': 200}})
        self.assertIn('report_http_status 201', self.ship('HTTP 200 instead of 201: refused', 1, new))
        self.record(new, steps={**steps, 'bug_report': {**steps['bug_report'], 'report_received_at': '2026-12-16T15:00:00Z'}})
        self.assertIn('disagrees with the timestamp in intake_blob_path', self.ship('blob/timestamp mismatch: refused', 1, new))

        # Downgrade 5.4.0 -> 5.3.0 refused even without --previous-tag
        self.record(new, previous_version='5.4.0')
        self.assertIn('not older than target', self.ship('downgrade 5.4.0 -> 5.3.0: refused', 1, new, prev_tag=''))

    def test_6_ship_dag_permissions_launcher_and_encrypted_proof(self):
        self.assertTrue(SHIP[True]['workflow_dispatch']['inputs']['rc_tag']['required'])
        self.assertEqual(SHIP['jobs']['stage']['permissions'], {'contents': 'write'})
        self.assertEqual(SHIP['jobs']['pin-evidence']['environment'], 'build')
        self.assertEqual(SHIP['jobs']['pin-evidence']['permissions'], {'contents': 'read'})
        check = SHIP['jobs']['check']
        self.assertEqual(set(check['needs']), {'stage', 'pin-evidence'})
        self.assertEqual(check['environment'], 'build')
        self.assertEqual(check['permissions'], {'contents': 'read'})
        names = [s.get('name') for s in check['steps']]
        self.assertLess(names.index('Release gate'), names.index(STEP_NAME))
        self.assertIn('Found by name in the app launcher and opens', names)
        self.assertIn('Encrypt hosted preflight proof screenshots and logs before upload', names)
        upload_names = [s['with']['name'] for s in check['steps'] if s.get('uses', '').startswith('actions/upload-artifact')]
        self.assertIn('proof-encrypted-${{ matrix.os }}', upload_names)
        self.assertNotIn('proof-${{ matrix.os }}', upload_names)

        brief = SHIP['jobs']['approval-brief']
        self.assertEqual(set(brief['needs']), {'stage', 'pin-evidence', 'check'})
        self.assertEqual(brief['permissions'], {'contents': 'read'})
        publish = SHIP['jobs']['publish']
        self.assertEqual(set(publish['needs']), {'stage', 'pin-evidence', 'check', 'approval-brief'})
        self.assertEqual(publish['environment'], 'ship')


class WebRecord(unittest.TestCase):
    TREE = 'f' * 40

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def check(self, label, expected, *changed):
        (self.root / 'changed.txt').write_text('\n'.join(changed) + '\n')
        result = subprocess.run([sys.executable, '-I', str(REPO / '.github/check-e2e-record.py'), self.TREE, 'web', '-',
                                 str(self.root / 'changed.txt'), str(self.root / 'e2e')], capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode, expected, out)
        return out

    def record(self, **override):
        folder = self.root / 'e2e' / self.TREE
        folder.mkdir(parents=True, exist_ok=True)
        steps = {}
        for name in ['open_preview', 'sign_up', 'accept_terms', 'download']:
            (folder / f'web-{name}.png').write_bytes(make_real_png(f'web:{name}'))
            steps[name] = {'result': 'pass', 'screenshot': f'web-{name}.png'}
        record = {'preview_url': 'https://estimator-git-x.vercel.app', 'fresh_install': True, 'used_workarounds': False,
                  'result': 'pass', 'machine': 'Acer, new Chrome profile', 'tester': 'Codex screen work',
                  'date': '2026-12-11', 'steps': steps}
        record.update(override)
        (folder / 'web.json').write_text(json.dumps(record))
        return steps

    def test_web_record_rules_unchanged(self):
        self.assertIn('no readable E2E record', self.check('site/index.html no record: refused', 1, 'site/index.html'))
        self.assertIn('no front-end change for web', self.check('backend only: skipped', 0, 'site/api/accept.py'))
        self.record()
        self.assertIn('passed every required check', self.check('complete web record: passes', 0, 'site/index.html'))


RECHECK_NAME = 'The draft still holds the files and Estimator commit every check leg verified'
RECHECK = next(s for s in SHIP['jobs']['publish']['steps'] if s.get('name') == RECHECK_NAME)['run']
GH_PUBLISH = '''#!/bin/sh
case "$2" in
  download) while [ $# -gt 0 ]; do [ "$1" = -D ] && dir="$2"; shift; done; mkdir -p "$dir"; cp "$FAKE_DRAFT"/* "$dir" ;;
  view) cat "$FAKE_RC_JSON" ;;
esac
'''


@unittest.skipUnless(sys.platform == 'linux', 'publish runs on ubuntu (GNU sha256sum --strict)')
class PublishRecheck(unittest.TestCase):
    COMMIT = 'c' * 40
    EVIDENCE = 'e' * 40

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'bin').mkdir()
        (self.root / 'bin/gh').write_text(GH_PUBLISH)
        (self.root / 'bin/gh').chmod(0o755)
        self.draft = self.root / 'draft'
        self.draft.mkdir()
        legs = {'windows-latest': ['TakeoffPal-Setup.exe'], 'macos-15': ['TakeoffPal-Mac-arm64.dmg'],
                'ubuntu-latest': ['TakeoffPal-Linux-x86_64.AppImage', 'TakeoffPal-Linux-x86_64.tar.gz']}
        self.rc_assets = []
        for os_name, files in legs.items():
            leg = self.root / f'verified/verified-{os_name}'
            leg.mkdir(parents=True)
            sums = ''
            for name in files + [f + '.sha256' for f in files if not f.endswith('.tar.gz')]:
                (self.draft / name).write_bytes(name.encode())
                digest = hashlib.sha256(name.encode()).hexdigest()
                sums += f'{digest}  {name}\n'
                if not name.endswith('.sha256'):
                    self.rc_assets.append({'name': name, 'digest': f'sha256:{digest}'})
            (leg / 'sha256').write_text(sums, newline='\n')
            (leg / 'commit').write_text(self.COMMIT + '\n', newline='\n')
            (leg / 'evidence_commit').write_text(self.EVIDENCE + '\n', newline='\n')
        self.rc_json = self.root / 'rc.json'
        self.rc_json.write_text(json.dumps({'isDraft': True, 'isPrerelease': False, 'assets': self.rc_assets}))
        self.write_approved_from_draft()

    def write_approved_from_draft(self):
        approved = self.root / 'approved'
        approved.mkdir(exist_ok=True)
        files = sorted(p for p in self.draft.iterdir() if p.is_file())
        (approved / 'approved-assets.txt').write_text('\n'.join(p.name for p in files) + '\n', newline='\n')
        manifest = ''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in files)
        (approved / 'approved-manifest.sha256').write_text(manifest, newline='\n')
        (approved / 'approved-commit').write_text(self.COMMIT + '\n', newline='\n')
        (approved / 'approved-evidence-commit').write_text(self.EVIDENCE + '\n', newline='\n')

    def tearDown(self):
        self.temp.cleanup()

    def publish(self, label, expected, rc_tag='rc-v5.3.0-1'):
        env = {**os.environ, 'PATH': f'{self.root / "bin"}{os.pathsep}{os.environ["PATH"]}', 'TAG': 'v5.3.0',
               'RC_TAG': rc_tag, 'RUNNER_TEMP': str(self.root), 'GITHUB_REPOSITORY': 'o/r',
               'FAKE_DRAFT': str(self.draft), 'FAKE_RC_JSON': str(self.rc_json)}
        shutil.rmtree(self.root / 'again', ignore_errors=True)
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', RECHECK], env=env, capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_approved_update_note_cannot_appear_disappear_or_change_after_brief(self):
        self.publish('approved 7-asset draft: passes', 0)
        # Adding latest.json after approval-brief MUST fail!
        (self.draft / 'latest.json').write_bytes(b'{"sequence":12}')
        (self.draft / 'latest.json.sig').write_bytes(b'sig')
        self.assertIn('draft asset list changed after approval-brief', self.publish('note added after approval: refused', 1))

        # Re-approve with latest.json included -> passes, then mutating rollout schedule MUST fail!
        self.write_approved_from_draft()
        self.publish('approved 9-asset draft with note: passes', 0)
        (self.draft / 'latest.json').write_bytes(b'{"sequence":12,"rollout":{"start_utc":"2026-12-17T00:00:00Z"}}')
        self.assertIn('changed after approval-brief', self.publish('note mutated after approval: refused', 1))

        # Removing latest.json after approval MUST fail!
        (self.draft / 'latest.json').unlink()
        (self.draft / 'latest.json.sig').unlink()
        self.assertIn('draft asset list changed after approval-brief', self.publish('note removed after approval: refused', 1))

    def test_2_evidence_commit_and_private_rc_cross_check(self):
        (self.root / 'verified/verified-macos-15/evidence_commit').write_text('0' * 40 + '\n', newline='\n')
        self.assertIn('Evidence commit differs', self.publish('mismatched evidence_commit across legs: refused', 1))
        (self.root / 'verified/verified-macos-15/evidence_commit').write_text(self.EVIDENCE + '\n', newline='\n')
        self.rc_json.write_text(json.dumps({'isDraft': False, 'isPrerelease': True, 'assets': self.rc_assets}))
        self.assertIn('must be a private draft release', self.publish('public prerelease as RC: refused', 1))


if __name__ == '__main__':
    unittest.main(verbosity=2)
