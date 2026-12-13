"""Ship's fresh-install E2E record step (its bash from ship.yml, which runs check-e2e-record.py) on a real git range,
and publish's recheck of the draft against what check verified, with gh stubbed in publish's; Linux or macOS, no secrets.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_e2e_record.py

Built from the Dec 10 2026 Mac failure (Gatekeeper had to be removed by hand, right-click paste and plan upload failed):
a macOS release whose range touches frontend/ with no record is refused. Then each way a record can fall short."""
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
STEP_NAME = 'Fresh-install E2E record - a front-end change needs a real person\'s passing record for this platform'
BODY = next(s for s in SHIP['jobs']['check']['steps'] if s.get('name') == STEP_NAME)['run']
STEPS = ['download', 'install', 'open', 'sign_in', 'paste_right_click', 'plan_upload', 'save_reopen']
FLOW = ['chat_start', 'retry_start', 'copy_paste', 'bug_report', 'single_instance', 'wheel_trackpad']
STEPS += FLOW + ['upgrade_' + step for step in FLOW]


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

    def record(self, **override):
        folder = self.checkout / 'e2e/v5.3.0'
        folder.mkdir(parents=True, exist_ok=True)
        steps = {}
        for name in STEPS:
            (folder / f'macos-{name}.png').write_bytes(b'png')
            steps[name] = {'result': 'pass', 'screenshot': f'macos-{name}.png'}
        steps['bug_report']['report_id'] = 'ab' * 16
        steps['upgrade_bug_report']['report_id'] = 'cd' * 16
        record = {'upgrade_from': '5.2.0', 'installer_sha256': hashlib.sha256(self.installer.read_bytes()).hexdigest(), 'fresh_install': True,
                  'used_workarounds': False, 'result': 'pass', 'machine': 'MacBook Air M2, new user "fresh"',
                  'tester': 'Codex screen work', 'date': '2026-12-11', 'steps': steps}
        record.update(override)
        (folder / 'macos.json').write_text(json.dumps(record))
        return folder

    def ship(self, label, expected, new, prev=None, runner_os='macOS'):
        """new: the commit in the build's own build-manifest.json (None: no manifest)."""
        prev_file = self.root / 'prev'  # the download step's read of the last Latest's tag ('' : no commit there)
        prev_file.unlink(missing_ok=True)
        if prev != '':
            prev_file.write_text((self.prev if prev is None else prev) + '\n')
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
        print(f'  {label}: exit {result.returncode}\n' + ''.join(f'    {line}\n' for line in out.splitlines()), flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_mac_frontend_change_with_no_record_is_refused(self):
        new = self.change('frontend/src/App.tsx')
        out = self.ship('macOS, frontend/ changed, no record: refused', 1, new)
        self.assertIn('no readable E2E record', out)
        self.assertEqual((self.root / 'verified/commit').read_text().strip(), new)

    def test_record_falls_short(self):
        new = self.change('frontend/src/App.tsx')
        failing = self.record()
        steps = json.loads((failing / 'macos.json').read_text())['steps']
        self.record(steps={**steps, 'plan_upload': {'result': 'fail', 'screenshot': 'macos-plan_upload.png'}})
        self.assertIn('step plan_upload result', self.ship('a failing step (plan upload): refused', 1, new))
        self.record(installer_sha256='0' * 64)
        self.assertIn('installer_sha256', self.ship('a record of another build: refused', 1, new))
        self.record(used_workarounds=True)
        self.assertIn('used_workarounds', self.ship('Gatekeeper removed by hand (used_workarounds): refused', 1, new))
        self.record()
        (failing / 'macos-paste_right_click.png').write_bytes(b'')
        self.assertIn('paste_right_click screenshot', self.ship('an empty screenshot: refused', 1, new))
        (failing / 'macos-paste_right_click.png').unlink()
        self.ship('a missing screenshot: refused', 1, new)
        self.record(steps={k: v for k, v in steps.items() if k != 'sign_in'})
        self.assertIn('step sign_in is missing', self.ship('a missing step: refused', 1, new))
        self.record(fresh_install=False, result='fail', machine='')
        self.ship('not fresh, failed, no machine: refused', 1, new)
        self.record(tester=True)
        self.assertIn('tester is missing', self.ship('tester not text: refused', 1, new))

    def test_receipt_on_every_build(self):
        new = self.change('src/estimator/engine/rules.py')
        folder = self.record()
        steps = json.loads((folder / 'macos.json').read_text())['steps']
        self.record(steps={k: v for k, v in steps.items() if k != 'bug_report'})
        self.assertIn('step bug_report is missing', self.ship('no report, engine-only change', 1, new))
        for value in (None, '', ' ', '201', '20261213-120000-bug', True):
            steps['bug_report']['report_id'] = value
            self.record(steps=steps)
            self.assertIn('report_id', self.ship('no valid server receipt', 1, new))
        self.record()
        (folder / 'macos-bug_report.png').unlink()
        self.assertIn('bug_report screenshot', self.ship('missing receipt screenshot', 1, new))

    def test_both_scenarios_need_independent_proof(self):
        new = self.change('frontend/src/App.tsx')
        folder = self.record()
        steps = json.loads((folder / 'macos.json').read_text())['steps']
        for missing in ('chat_start', 'upgrade_retry_start', 'upgrade_wheel_trackpad', 'upgrade_bug_report'):
            self.record(steps={k: v for k, v in steps.items() if k != missing})
            self.assertIn(missing, self.ship('missing ' + missing, 1, new))
        self.record(upgrade_from='')
        self.assertIn('upgrade_from', self.ship('no previous version', 1, new))
        steps['upgrade_bug_report']['report_id'] = steps['bug_report']['report_id']
        self.record(steps=steps)
        self.assertIn('report_id', self.ship('reused receipt', 1, new))
        steps['upgrade_copy_paste']['screenshot'] = steps['copy_paste']['screenshot']
        self.record(steps=steps)
        self.assertIn('reused screenshot', self.ship('reused proof', 1, new))

    def test_complete_record_passes(self):
        self.record()
        out = self.ship('a complete passing record: published', 0, self.change('src/estimator/application/api.py'))
        self.assertIn('fresh install passed every step', out)

    def test_no_frontend_change_still_needs_a_receipt(self):
        out = self.ship('only engine and Windows paths changed: receipt needed', 1,
                        self.change('src/estimator/engine/rules.py', 'scripts/install_windows_app.ps1'))
        self.assertIn('E2E record (macos): no readable E2E record', out)
        out = self.ship('the same range on Windows: refused', 1, self.git('rev-parse', 'HEAD'), runner_os='Windows')
        self.assertIn('E2E record (windows): no readable E2E record', out)

    def test_paths_git_would_quote_or_rename_and_runtime_locks_count(self):
        out = self.ship('frontend/café.png added (git would quote it): refused', 1, self.change('frontend/café.png'))
        self.assertIn('E2E record (macos)', out)
        self.change('frontend/old.ts')
        self.git('mv', 'frontend/old.ts', 'old.ts')
        self.git('commit', '-q', '-m', 'moved out of frontend/')
        self.prev = self.git('rev-parse', 'HEAD~1')
        self.ship('a file moved out of frontend/: refused', 1, self.git('rev-parse', 'HEAD'))
        self.prev = self.git('rev-parse', 'HEAD')
        self.ship('requirements-macos.lock changed (the Qt runtime): refused', 1, self.change('requirements-macos.lock'))
        out = self.ship('the same range on Linux: receipt needed', 1, self.git('rev-parse', 'HEAD'), runner_os='Linux')
        self.assertIn('E2E record (linux): no readable E2E record', out)
        out = self.ship('frontend/ on Linux, no record: refused', 1, self.change('frontend/x.ts'), runner_os='Linux')
        self.assertIn('E2E record (linux): no readable E2E record', out)

    def test_unknown_range_means_required(self):
        new = self.change('README.md')
        self.ship('last Latest tag names no commit: refused', 1, new, prev='')
        self.ship('last Latest commit not in the clone: refused', 1, new, prev='a' * 40)
        self.ship('no build-manifest.json in the gate\'s unpack: refused', 1, None)

    def test_ship_runs_it_on_every_leg_before_publish(self):
        check = SHIP['jobs']['check']
        names = [s.get('name') for s in check['steps']]
        step = check['steps'][names.index(STEP_NAME)]
        self.assertNotIn('if', step)
        upload = next(i for i, s in enumerate(check['steps']) if s.get('uses', '').startswith('actions/upload-artifact')
                      and s['with']['name'].startswith('verified-'))
        # after the gate reads the build's commit, recorded before the install test runs the draft's code
        self.assertLess(names.index('Release gate'), names.index(STEP_NAME))
        self.assertLess(names.index(STEP_NAME), upload)
        self.assertLess(upload, names.index('Install, open, save and reopen'))
        self.assertNotIn('env', check['steps'][names.index(STEP_NAME)])  # no token once draft code may have run
        self.assertEqual(len(check['strategy']['matrix']['include']), 3)
        publish = SHIP['jobs']['publish']
        self.assertEqual(publish['needs'], 'check')
        pnames = [s.get('name') for s in publish['steps']]
        self.assertLess(pnames.index(RECHECK_NAME), pnames.index('Push the release tag and publish the draft as Latest'))


class WebRecord(unittest.TestCase):
    """Estimator's site PRs run the same checker: platform web, the record in e2e/<tree hash of site/>/web.json."""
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
        print(f'  {label}: exit {result.returncode}\n' + ''.join(f'    {line}\n' for line in out.splitlines()), flush=True)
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
        self.assertIn('fresh install passed every step', self.check('a complete web record: passes', 0, 'site/index.html'))
        self.record(preview_url='')
        self.assertIn('preview_url is missing', self.check('no preview URL: refused', 1, 'site/index.html'))
        self.record(steps={k: v for k, v in steps.items() if k != 'accept_terms'})
        self.assertIn('step accept_terms is missing', self.check('terms not accepted: refused', 1, 'site/index.html'))
        self.record(used_workarounds=True)
        self.check('a workaround: refused', 1, 'site/index.html')


RECHECK_NAME ='The draft still holds the files and Estimator commit every check leg verified'
RECHECK = next(s for s in SHIP['jobs']['publish']['steps'] if s.get('name') == RECHECK_NAME)['run']
GH_PUBLISH = '''#!/bin/sh
case "$2" in
  download) while [ $# -gt 0 ]; do [ "$1" = -D ] && dir="$2"; shift; done; mkdir -p "$dir"; cp "$FAKE_DRAFT"/* "$dir" ;;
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
        for os_name, files in legs.items():  # what each check leg downloaded and recorded
            leg = self.root / f'verified/verified-{os_name}'
            leg.mkdir(parents=True)
            sums = ''
            for name in files + [f + '.sha256' for f in files if not f.endswith('.tar.gz')]:
                (self.draft / name).write_bytes(name.encode())
                sums += f'{hashlib.sha256(name.encode()).hexdigest()}  {name}\n'
            (leg / 'sha256').write_text(sums, newline='\n')  # as check writes it on every leg, Windows included
            (leg / 'commit').write_text(self.COMMIT + '\n', newline='\n')

    def tearDown(self):
        self.temp.cleanup()

    def publish(self, label, expected):
        env = {**os.environ, 'PATH': f'{self.root / "bin"}{os.pathsep}{os.environ["PATH"]}', 'TAG': 'v5.3.0',
               'RUNNER_TEMP': str(self.root), 'GITHUB_REPOSITORY': 'o/r',
               'FAKE_DRAFT': str(self.draft)}
        shutil.rmtree(self.root / 'again', ignore_errors=True)
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', RECHECK], env=env, capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}\n' + ''.join(f'    {line}\n' for line in out.splitlines()), flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_installer_changed_after_check_is_refused(self):
        self.publish('the draft as checked: published', 0)
        self.assertEqual((self.root / 'commit').read_text().strip(), self.COMMIT)  # for the release tag
        (self.draft / 'TakeoffPal-Mac-arm64.dmg').write_bytes(b'another build')
        out = self.publish('the DMG replaced after check: refused', 1)
        self.assertIn('The draft changed after the check job verified it', out)

    def test_commit_and_legs(self):
        (self.root / 'verified/verified-macos-15/commit').write_text('d' * 40 + '\n', newline='\n')
        self.assertIn('did not all verify one', self.publish('legs verified different commits: refused', 1))
        shutil.rmtree(self.root / 'verified/verified-macos-15')
        self.publish('a leg missing: refused', 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
