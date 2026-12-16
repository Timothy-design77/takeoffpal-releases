"""Ship's hardened E2E record step (exact bash from ship.yml -> check-e2e-record.py) and publish's
recheck + pre-release hash cross-check, with gh stubbed; Linux or macOS, no secrets.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_e2e_record.py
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
SHIP = yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())
STEP_NAME = "Fresh-install E2E record - a front-end change needs a real person's passing record for this platform"
BODY = next(s for s in SHIP['jobs']['check']['steps'] if s.get('name') == STEP_NAME)['run']
DESKTOP_STEPS = [
    'download', 'install_open', 'unlock_and_signin', 'mixed_takeoff', 'failed_start_retry',
    'copy_paste', 'bug_report', 'save_quit_reopen', 'upgrade_from_previous', 'rollback',
]
MAC_STEPS = DESKTOP_STEPS + ['wheel_trackpad']


def fake_png(seed: str) -> bytes:
    """Minimal valid PNG signature + unique bytes per step so content-reuse checks pass for distinct shots."""
    return b'\x89PNG\r\n\x1a\n' + hashlib.sha256(seed.encode()).digest()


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
        for name in names:
            shot = f'{platform}-{name}.png'
            (folder / shot).write_bytes(fake_png(f'{platform}:{name}'))
            entry = {'result': 'pass', 'screenshot': shot}
            if name == 'unlock_and_signin':
                entry['ai_provider'] = 'chatgpt'
            elif name == 'mixed_takeoff':
                entry.update({'mixed_trade_pdf': True, 'non_e_sheet_included': True, 'sheets_total': 3, 'ai_marks_placed': 4})
            elif name == 'bug_report':
                entry['report_id'] = 'a' * 32
            elif name == 'upgrade_from_previous':
                entry['report_id'] = 'b' * 32
            steps[name] = entry
        return steps

    def record(self, commit: str, platform: str = 'macos', **override):
        folder = self.checkout / 'e2e/v5.3.0'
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
        return folder, record

    def ship(self, label, expected, new, prev=None, prev_tag='v5.2.0', runner_os='macOS'):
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
        env = {**os.environ, 'TAG': 'v5.3.0', 'RUNNER_OS': runner_os, 'RUNNER_TEMP': str(self.root),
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

    def test_complete_record_passes_and_writes_summary(self):
        new = self.change('frontend/src/App.tsx')
        self.record(new, 'macos')
        out = self.ship('complete macOS record: passes', 0, new, runner_os='macOS')
        self.assertIn('passed every required check', out)
        summary = (self.root / 'verified/e2e-summary.md').read_text()
        self.assertIn('mac-tart-e2e-agent', summary)
        self.assertIn('a' * 32, summary)
        self.assertIn('b' * 32, summary)
        self.record(new, 'windows')
        self.ship('complete Windows record (no wheel_trackpad needed): passes', 0, new, runner_os='Windows')
        self.record(new, 'linux')
        self.ship('complete Linux record: passes', 0, new, runner_os='Linux')

    def test_airgap_violations_are_refused(self):
        new = self.change('frontend/src/App.tsx')
        self.record(new, builder='Agent-A', tester='agent-a')
        self.assertIn('airgap violation: builder and tester', self.ship('same builder and tester: refused', 1, new))
        for bad_machine in ('GitHub Actions ubuntu-latest', 'macos-15 runner', 'hosted runner VM'):
            self.record(new, machine=bad_machine)
            self.assertIn('airgap violation', self.ship(f'hosted machine {bad_machine!r}: refused', 1, new))
        self.record(new, tester='github-actions[bot]')
        self.assertIn('airgap violation', self.ship('hosted tester: refused', 1, new))
        self.record(new, builder='')
        self.assertIn('builder is missing', self.ship('missing builder: refused', 1, new))

    def test_521_post_mortem_loopholes_are_closed(self):
        new = self.change('src/estimator/application/agent_takeoff.py')
        folder, rec = self.record(new)
        steps = rec['steps']

        # License unlock alone without AI provider
        self.record(new, steps={**steps, 'unlock_and_signin': {'result': 'pass', 'screenshot': 'macos-unlock_and_signin.png'}})
        self.assertIn('ai_provider', self.ship('license unlock without AI provider: refused', 1, new))

        # E-only or manual-only takeoff
        self.record(new, steps={**steps, 'mixed_takeoff': {**steps['mixed_takeoff'], 'non_e_sheet_included': False}})
        self.assertIn('non_e_sheet_included', self.ship('non-E sheet excluded: refused', 1, new))
        self.record(new, steps={**steps, 'mixed_takeoff': {**steps['mixed_takeoff'], 'mixed_trade_pdf': False}})
        self.assertIn('mixed_trade_pdf', self.ship('non-mixed PDF: refused', 1, new))
        self.record(new, steps={**steps, 'mixed_takeoff': {**steps['mixed_takeoff'], 'sheets_total': 1}})
        self.assertIn('sheets_total', self.ship('single-sheet PDF: refused', 1, new))
        self.record(new, steps={**steps, 'mixed_takeoff': {**steps['mixed_takeoff'], 'ai_marks_placed': 0}})
        self.assertIn('ai_marks_placed', self.ship('zero AI marks placed: refused', 1, new))

        # Duplicate or missing bug-report receipt IDs
        self.record(new, steps={**steps, 'bug_report': {'result': 'pass', 'screenshot': 'macos-bug_report.png'}})
        self.assertIn('32-hex server report_id', self.ship('missing fresh report_id: refused', 1, new))
        self.record(new, steps={**steps, 'upgrade_from_previous': {**steps['upgrade_from_previous'], 'report_id': 'a' * 32}})
        self.assertIn('reused server report_id', self.ship('duplicate report_id across fresh/upgrade: refused', 1, new))

        # Missing rollback or macOS wheel_trackpad
        self.record(new, steps={k: v for k, v in steps.items() if k != 'rollback'})
        self.assertIn('step rollback is missing', self.ship('missing rollback step: refused', 1, new))
        self.record(new, steps={k: v for k, v in steps.items() if k != 'wheel_trackpad'})
        self.assertIn('step wheel_trackpad is missing', self.ship('macOS missing wheel_trackpad: refused', 1, new))

    def test_provenance_and_screenshot_integrity(self):
        new = self.change('frontend/src/App.tsx')
        folder, rec = self.record(new)
        steps = rec['steps']

        self.record(new, installer_sha256='0' * 64)
        self.assertIn('installer_sha256', self.ship('wrong installer sha: refused', 1, new))
        self.record(new, estimator_commit='0' * 40)
        self.assertIn('estimator_commit', self.ship('wrong commit: refused', 1, new))
        self.record(new, previous_version='5.1.0')
        self.assertIn('previous_version', self.ship('previous_version != Latest: refused', 1, new))
        self.record(new, used_workarounds=True)
        self.assertIn('used_workarounds', self.ship('used_workarounds true: refused', 1, new))
        self.record(new, fresh_install=False, result='fail', date='bad-date')
        self.ship('bad flags/date: refused', 1, new)

        # Fake text screenshot (not PNG/JPEG/WebP)
        self.record(new)
        (folder / 'macos-download.png').write_bytes(b'not a real png at all')
        self.assertIn('not a valid PNG', self.ship('non-image screenshot: refused', 1, new))

        # Copied identical bytes across two steps
        self.record(new)
        (folder / 'macos-copy_paste.png').write_bytes((folder / 'macos-download.png').read_bytes())
        self.assertIn('reused identical screenshot image bytes', self.ship('duplicate image bytes: refused', 1, new))

        # Path traversal
        self.record(new, steps={**steps, 'download': {'result': 'pass', 'screenshot': '../escape.png'}})
        self.assertIn('outside', self.ship('path traversal screenshot: refused', 1, new))

        # Symlink screenshot
        self.record(new)
        (folder / 'macos-rollback.png').unlink()
        (folder / 'macos-rollback.png').symlink_to(folder / 'macos-download.png')
        self.assertIn('symlink', self.ship('symlink screenshot: refused', 1, new))

    def test_ship_step_ordering_and_environment_airgap(self):
        check = SHIP['jobs']['check']
        self.assertEqual(check['environment'], 'build')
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
        publish = SHIP['jobs']['publish']
        self.assertEqual(publish['needs'], 'check')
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
            (folder / f'web-{name}.png').write_bytes(b'png')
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
        for path in ('site/terms/index.html', 'site/site.css', 'site/site.js', 'site/assets/shots/app.webp',
                     'site/vercel.json', 'site/.vercelignore', 'site/api/_signup_page.py', 'site/api/register.py',
                     'site/api/_microcopy.json'):
            self.check(f'{path} changed, no record: refused', 1, path)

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
  view) cat "$FAKE_PRE_JSON" ;;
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
        self.pre_assets = []
        for os_name, files in legs.items():
            leg = self.root / f'verified/verified-{os_name}'
            leg.mkdir(parents=True)
            sums = ''
            for name in files + [f + '.sha256' for f in files if not f.endswith('.tar.gz')]:
                (self.draft / name).write_bytes(name.encode())
                digest = hashlib.sha256(name.encode()).hexdigest()
                sums += f'{digest}  {name}\n'
                if not name.endswith('.sha256'):
                    self.pre_assets.append({'name': name, 'digest': f'sha256:{digest}'})
            (leg / 'sha256').write_text(sums, newline='\n')
            (leg / 'commit').write_text(self.COMMIT + '\n', newline='\n')
        self.pre_json = self.root / 'pre.json'
        self.pre_json.write_text(json.dumps({'isDraft': False, 'isPrerelease': True, 'assets': self.pre_assets}))

    def tearDown(self):
        self.temp.cleanup()

    def publish(self, label, expected, prerelease_tag=''):
        env = {**os.environ, 'PATH': f'{self.root / "bin"}{os.pathsep}{os.environ["PATH"]}', 'TAG': 'v5.3.0',
               'PRERELEASE_TAG': prerelease_tag, 'RUNNER_TEMP': str(self.root), 'GITHUB_REPOSITORY': 'o/r',
               'FAKE_DRAFT': str(self.draft), 'FAKE_PRE_JSON': str(self.pre_json)}
        shutil.rmtree(self.root / 'again', ignore_errors=True)
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', RECHECK], env=env, capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_installer_changed_after_check_is_refused(self):
        self.publish('the draft as checked: passes', 0)
        self.assertEqual((self.root / 'commit').read_text().strip(), self.COMMIT)
        (self.draft / 'TakeoffPal-Mac-arm64.dmg').write_bytes(b'another build')
        out = self.publish('the DMG replaced after check: refused', 1)
        self.assertIn('The draft changed after the check job verified it', out)

    def test_prerelease_hash_cross_check(self):
        self.publish('matching human-tested pre-release: passes', 0, prerelease_tag='test-v5.3.0-rc1')
        self.publish('invalid pre-release tag format: refused', 1, prerelease_tag='v5.3.0')
        bad = {'isDraft': False, 'isPrerelease': True,
               'assets': [{**a, 'digest': 'sha256:' + '0' * 64} if a['name'] == 'TakeoffPal-Setup.exe' else a for a in self.pre_assets]}
        self.pre_json.write_text(json.dumps(bad))
        self.assertIn('differs from pre-release', self.publish('mismatched pre-release hash: refused', 1, prerelease_tag='test-v5.3.0-rc1'))

    def test_commit_and_legs(self):
        (self.root / 'verified/verified-macos-15/commit').write_text('d' * 40 + '\n', newline='\n')
        self.assertIn('did not all verify one', self.publish('legs verified different commits: refused', 1))
        shutil.rmtree(self.root / 'verified/verified-macos-15')
        self.publish('a leg missing: refused', 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
