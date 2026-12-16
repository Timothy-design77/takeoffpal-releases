"""Ship's hardened E2E record step (exact bash from ship.yml -> check-e2e-record.py) and publish's
recheck + required private RC draft cross-check, with gh stubbed; Linux or macOS, no secrets.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_e2e_record.py
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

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
    """Create a genuine, readable, CRC-valid RGB PNG (>= 64x64) with unique pixel data per seed."""
    digest = hashlib.sha256(seed.encode()).digest()

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xffffffff
        return struct.pack('>I', len(data)) + ctype + data + struct.pack('>I', crc)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    rows = []
    for y in range(height):
        r = (digest[0] + y) % 256
        g = (digest[1] + y * 3) % 256
        b = (digest[2] + digest[y % len(digest)]) % 256
        rows.append(b'\x00' + bytes((r, g, b)) * width)
    idat = zlib.compress(b''.join(rows))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', idat) + chunk(b'IEND', b'')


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
        self.git('init', '-q')
        self.git('commit', '-q', '--allow-empty', '-m', 'last Latest')
        self.prev = self.git('rev-parse', 'HEAD')

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        est = self.root / 'estimator'
        est.mkdir(exist_ok=True)
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
               'GIT_COMMITTER_EMAIL': 't@t'}
        return subprocess.run(['git', '-C', str(est), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def change(self, *paths):
        for path in paths:
            f = self.root / 'estimator' / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text('changed')
            self.git('add', path)
        self.git('commit', '-q', '-m', 'this draft')
        return self.git('rev-parse', 'HEAD')

    def make_steps(self, folder: Path, platform: str):
        names = MAC_STEPS if platform == 'macos' else DESKTOP_STEPS
        steps = {}
        fresh_id = hashlib.sha256(f'{platform}:fresh'.encode()).hexdigest()[:32]
        upgrade_id = hashlib.sha256(f'{platform}:upgrade'.encode()).hexdigest()[:32]
        for name in names:
            shot = f'{platform}-{name}.png'
            (folder / shot).write_bytes(make_real_png(f'{platform}:{name}'))
            entry = {'result': 'pass', 'screenshot': shot}
            if name == 'unlock_and_signin':
                entry['ai_provider'] = 'chatgpt'
            elif name == 'mixed_takeoff':
                entry.update({'mixed_trade_pdf': True, 'non_e_sheet_included': True, 'sheets_total': 3, 'ai_marks_placed': 4})
            elif name == 'bug_report':
                entry.update({
                    'report_id': fresh_id,
                    'report_http_status': 200,
                    'report_received_at': '2026-12-16T14:20:00Z',
                    'server_receipt_confirmed': True,
                })
            elif name == 'upgrade_from_previous':
                entry.update({
                    'upgraded_from': '5.2.0',
                    'upgraded_to': '5.3.0',
                    'report_id': upgrade_id,
                    'report_http_status': 201,
                    'report_received_at': '2026-12-16T14:40:00Z',
                    'server_receipt_confirmed': True,
                })
            steps[name] = entry
        return steps

    def write_signoff(self, folder: Path, commit: str, rc_tag: str = 'rc-v5.3.0-1', **override):
        sha = hashlib.sha256(self.installer.read_bytes()).hexdigest()
        signoff = {
            'rc_tag': rc_tag,
            'estimator_commit': commit,
            'installer_sha256': {'windows': sha, 'macos': sha, 'linux': sha},
            'reviewer': 'Timothy-design77',
            'result': 'pass',
            'date': '2026-12-16',
            'notes': 'Verified RC draft on Windows and macOS; screenshots reviewed.',
        }
        signoff.update(override)
        (folder / 'human-signoff.json').write_text(json.dumps(signoff))
        return signoff

    def record(self, commit: str, platform: str = 'macos', *, include_signoff: bool = True, signoff_override=None, **override):
        folder = self.root / 'estimator/e2e/v5.3.0'
        folder.mkdir(parents=True, exist_ok=True)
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
            'machine': 'MacBook Air Tart VM (tp-pristine-mac + tp-upgrade-mac)',
            'date': '2026-12-16',
            'steps': steps,
        }
        record.update(override)
        (folder / f'{platform}.json').write_text(json.dumps(record))
        if include_signoff:
            self.write_signoff(folder, commit, **(signoff_override or {}))
        else:
            (folder / 'human-signoff.json').unlink(missing_ok=True)
        return folder, record

    def ship(self, label, expected, new, prev=None, prev_tag='v5.2.0', rc_tag='rc-v5.3.0-1', runner_os='macOS'):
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
            (build / 'build-manifest.json').write_text(json.dumps({'source_commit': new, 'files': {}}))
        env = {**os.environ, 'TAG': 'v5.3.0', 'RC_TAG': rc_tag, 'RUNNER_OS': runner_os, 'RUNNER_TEMP': str(self.root),
               'PYTHON': sys.executable, 'INSTALLER': self.installer.name}
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', BODY], cwd=self.checkout, env=env,
                                capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_desktop_always_requires_record_even_on_backend_change(self):
        new = self.change('src/estimator/readers/reader_models.py')
        out = self.ship('macOS backend/reader change with no record: refused', 1, new)
        self.assertIn('no readable E2E record', out)
        self.assertEqual((self.root / 'verified/commit').read_text().strip(), new)

    def test_complete_record_passes_and_writes_public_safe_summary(self):
        new = self.change('frontend/src/App.tsx')
        _, rec = self.record(new, 'macos')
        out = self.ship('complete macOS record + human signoff: passes', 0, new, runner_os='macOS')
        self.assertIn('passed every required check', out)
        summary = (self.root / 'verified/e2e-summary.md').read_text()
        # Public summary must show pass & hashes, NEVER tester/machine/reviewer details or receipt IDs!
        self.assertIn('macos (v5.3.0) — PASS', summary)
        self.assertIn('rc-v5.3.0-1', summary)
        self.assertNotIn('mac-tart-e2e-agent', summary)
        self.assertNotIn('MacBook Air Tart VM', summary)
        self.assertNotIn('Timothy-design77', summary)
        self.assertNotIn(rec['steps']['bug_report']['report_id'], summary)
        self.assertNotIn(rec['steps']['upgrade_from_previous']['report_id'], summary)
        self.record(new, 'windows')
        self.ship('complete Windows record (no wheel_trackpad needed): passes', 0, new, runner_os='Windows')
        self.record(new, 'linux')
        self.ship('complete Linux record: passes', 0, new, runner_os='Linux')

    def test_downgrade_and_missing_latest_are_refused(self):
        new = self.change('frontend/src/App.tsx')
        self.record(new, previous_version='5.4.0')
        # Even without --previous-tag (Latest unavailable), 5.4.0 -> 5.3.0 must be refused!
        res = subprocess.run([
            sys.executable, '-I', str(REPO / '.github/check-e2e-record.py'),
            'v5.3.0', 'macos', str(self.installer), str(self.root / 'changed.txt'),
            str(self.root / 'estimator/e2e'), '--commit', new,
        ], capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        self.assertIn('not older than target', res.stdout + res.stderr)
        # Ship also fails closed when prev_tag (Latest) is missing!
        self.record(new, previous_version='5.2.0')
        self.assertIn('actual older public Latest tag is required',
                      self.ship('missing Latest tag: refused', 1, new, prev_tag=''))

    def test_unreadable_fake_png_stubs_are_refused(self):
        new = self.change('frontend/src/App.tsx')
        folder, _ = self.record(new)
        # 40-byte PNG magic + sha256 (what old fixture accepted!) MUST be rejected now.
        (folder / 'macos-download.png').write_bytes(b'\x89PNG\r\n\x1a\n' + hashlib.sha256(b'stub').digest())
        self.assertIn('not a valid readable PNG', self.ship('unreadable 40-byte PNG stub: refused', 1, new))
        # Tiny 1x1 PNG MUST also be rejected (< 64x64).
        (folder / 'macos-download.png').write_bytes(make_real_png('tiny', width=1, height=1))
        self.assertIn('not a valid readable PNG', self.ship('1x1 tiny PNG: refused', 1, new))

    def test_human_signoff_and_receipt_confirmation_are_required(self):
        new = self.change('frontend/src/App.tsx')
        self.record(new, include_signoff=False)
        self.assertIn('no readable human-signoff.json', self.ship('missing human-signoff.json: refused', 1, new))
        self.record(new, signoff_override={'rc_tag': 'rc-v5.3.0-99'})
        self.assertIn('human-signoff.json rc_tag', self.ship('wrong signoff rc_tag: refused', 1, new))
        self.record(new, signoff_override={'installer_sha256': {'windows': '0' * 64, 'macos': '0' * 64, 'linux': '0' * 64}})
        self.assertIn('human-signoff.json installer_sha256.macos', self.ship('wrong signoff hash: refused', 1, new))
        self.record(new, signoff_override={'reviewer': 'mac-tart-e2e-agent'})
        self.assertIn('distinct from automated VM tester', self.ship('reviewer == tester: refused', 1, new))
        self.record(new, signoff_override={'reviewer': 'github-build-yml'})
        self.assertIn('distinct from builder', self.ship('reviewer == builder: refused', 1, new))

        # Unconfirmed server receipt or placeholder repeated-char report_id
        _, rec = self.record(new)
        steps = rec['steps']
        self.record(new, steps={**steps, 'bug_report': {**steps['bug_report'], 'server_receipt_confirmed': False}})
        self.assertIn('server_receipt_confirmed: true', self.ship('unconfirmed server receipt: refused', 1, new))
        self.record(new, steps={**steps, 'bug_report': {**steps['bug_report'], 'report_http_status': 500}})
        self.assertIn('report_http_status', self.ship('HTTP 500 receipt: refused', 1, new))
        self.record(new, steps={**steps, 'bug_report': {**steps['bug_report'], 'report_id': 'a' * 32}})
        self.assertIn('genuine 32-hex server report_id', self.ship('dummy repeated report_id: refused', 1, new))
        self.record(new, steps={**steps, 'upgrade_from_previous': {**steps['upgrade_from_previous'], 'upgraded_from': '5.1.0'}})
        self.assertIn('upgraded_from must equal previous_version', self.ship('wrong upgraded_from: refused', 1, new))

    def test_airgap_violations_and_provenance_are_refused(self):
        new = self.change('frontend/src/App.tsx')
        self.record(new, builder='Agent-A', tester='agent-a')
        self.assertIn('airgap violation: builder and tester', self.ship('same builder and tester: refused', 1, new))
        for bad_machine in ('GitHub Actions ubuntu-latest', 'macos-15 runner', 'hosted runner VM'):
            self.record(new, machine=bad_machine)
            self.assertIn('airgap violation', self.ship(f'hosted machine {bad_machine!r}: refused', 1, new))
        self.record(new, installer_sha256='0' * 64)
        self.assertIn('installer_sha256', self.ship('wrong installer sha: refused', 1, new))
        self.record(new, estimator_commit='0' * 40)
        self.assertIn('estimator_commit', self.ship('wrong commit: refused', 1, new))
        self.record(new, used_workarounds=True)
        self.assertIn('used_workarounds', self.ship('used_workarounds true: refused', 1, new))

        # Copied identical bytes across two steps
        folder, _ = self.record(new)
        (folder / 'macos-copy_paste.png').write_bytes((folder / 'macos-download.png').read_bytes())
        self.assertIn('reused identical screenshot image bytes', self.ship('duplicate image bytes: refused', 1, new))

    def test_ship_step_ordering_permissions_and_pre_approval_brief(self):
        self.assertTrue(SHIP[True]['workflow_dispatch']['inputs']['rc_tag']['required'])
        stage = SHIP['jobs']['stage']
        self.assertEqual(stage['permissions'], {'contents': 'write'})
        check = SHIP['jobs']['check']
        self.assertEqual(check['needs'], 'stage')
        self.assertEqual(check['environment'], 'build')
        self.assertEqual(check['permissions'], {'contents': 'read'})
        names = [s.get('name') for s in check['steps']]
        step = check['steps'][names.index(STEP_NAME)]
        self.assertNotIn('if', step)
        self.assertNotIn('env', step)
        upload = next(i for i, s in enumerate(check['steps']) if s.get('uses', '').startswith('actions/upload-artifact')
                      and s['with']['name'].startswith('verified-'))
        self.assertLess(names.index('Release gate'), names.index(STEP_NAME))
        self.assertLess(names.index(STEP_NAME), upload)
        self.assertLess(upload, names.index('Install, open, save and reopen'))
        self.assertEqual(len(check['strategy']['matrix']['include']), 3)

        brief = SHIP['jobs']['approval-brief']
        self.assertEqual(set(brief['needs']), {'stage', 'check'})
        self.assertEqual(brief['permissions'], {'contents': 'read'})
        self.assertNotIn('environment', brief)

        publish = SHIP['jobs']['publish']
        self.assertEqual(set(publish['needs']), {'stage', 'check', 'approval-brief'})
        self.assertEqual(publish['environment'], 'ship')
        pnames = [s.get('name') for s in publish['steps']]
        self.assertLess(pnames.index(RECHECK_NAME), pnames.index('Push the release tag and publish the draft as Latest'))


class WebRecord(unittest.TestCase):
    """Estimator's site PRs run the same checker: platform web, record in e2e/<tree hash of site/>/web.json."""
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

    def test_1_site_page_change_with_no_record_is_refused(self):
        out = self.check('site/index.html changed, no record: refused', 1, 'site/index.html')
        self.assertIn('E2E record (web): no readable E2E record', out)

    def test_no_customer_facing_change_needs_no_record(self):
        out = self.check('API logic, site tooling and tests only: no record needed', 0, 'site/api/accept.py',
                         'site/source/check-site.js', 'site/test_legal_pages.py', 'site/ops/export.py', 'README.md')
        self.assertIn('no front-end change for web, record not required', out)

    def test_web_record(self):
        steps = self.record()
        self.assertIn('passed every required check', self.check('a complete web record: passes', 0, 'site/index.html'))
        self.record(preview_url='')
        self.assertIn('preview_url is missing', self.check('no preview URL: refused', 1, 'site/index.html'))
        self.record(steps={k: v for k, v in steps.items() if k != 'accept_terms'})
        self.assertIn('step accept_terms is missing', self.check('terms not accepted: refused', 1, 'site/index.html'))
        self.record(used_workarounds=True)
        self.check('a workaround: refused', 1, 'site/index.html')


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
        self.rc_json = self.root / 'rc.json'
        self.rc_json.write_text(json.dumps({'isDraft': True, 'isPrerelease': False, 'assets': self.rc_assets}))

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

    def test_1_installer_changed_after_check_is_refused(self):
        self.publish('the draft and private RC draft as checked: passes', 0)
        self.assertEqual((self.root / 'commit').read_text().strip(), self.COMMIT)
        (self.draft / 'TakeoffPal-Mac-arm64.dmg').write_bytes(b'another build')
        out = self.publish('the DMG replaced after check: refused', 1)
        self.assertIn('The draft changed after the check job verified it', out)

    def test_required_private_rc_draft_cross_check(self):
        self.publish('missing rc_tag: refused', 1, rc_tag='')
        self.publish('public v-tag as rc_tag: refused', 1, rc_tag='v5.3.0')
        self.publish('rc_tag for wrong version: refused', 1, rc_tag='rc-v5.4.0-1')
        # Public pre-release instead of private draft MUST be refused!
        self.rc_json.write_text(json.dumps({'isDraft': False, 'isPrerelease': True, 'assets': self.rc_assets}))
        self.assertIn('must be a private draft release', self.publish('public prerelease as RC: refused', 1))
        # Mismatched installer hash on RC draft MUST be refused!
        bad = {'isDraft': True, 'isPrerelease': False,
               'assets': [{**a, 'digest': 'sha256:' + '0' * 64} if a['name'] == 'TakeoffPal-Setup.exe' else a for a in self.rc_assets]}
        self.rc_json.write_text(json.dumps(bad))
        self.assertIn('differs from private RC draft', self.publish('mismatched RC hash: refused', 1))

    def test_commit_and_legs(self):
        (self.root / 'verified/verified-macos-15/commit').write_text('d' * 40 + '\n', newline='\n')
        self.assertIn('did not all verify one', self.publish('legs verified different commits: refused', 1))
        shutil.rmtree(self.root / 'verified/verified-macos-15')
        self.publish('a leg missing: refused', 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
