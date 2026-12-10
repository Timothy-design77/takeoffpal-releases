"""Ship's fresh-install E2E record step (its bash from ship.yml, which runs check-e2e-record.py) on a real git range,
with gh stubbed; Linux or macOS, no secrets.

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
GH = '''#!/bin/sh
case " $* " in *" view -R "*) echo "$FAKE_LATEST_BODY" ;; *) echo "Estimator $FAKE_NEW (r/app-release)" ;; esac
'''


class E2ERecord(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'bin').mkdir()
        (self.root / 'bin/gh').write_text(GH)
        (self.root / 'bin/gh').chmod(0o755)
        (self.root / 'in').mkdir()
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
        record = {'installer_sha256': hashlib.sha256(self.installer.read_bytes()).hexdigest(), 'fresh_install': True,
                  'used_workarounds': False, 'result': 'pass', 'machine': 'MacBook Air M2, new user "fresh"',
                  'tester': 'Codex screen work', 'date': '2026-12-11', 'steps': steps}
        record.update(override)
        (folder / 'macos.json').write_text(json.dumps(record))
        return folder

    def ship(self, label, expected, new, latest_body=None, runner_os='macOS'):
        if latest_body is None:
            latest_body = f'Estimator {self.prev} (r/app-release)'
        env = {**os.environ, 'PATH': f'{self.root / "bin"}{os.pathsep}{os.environ["PATH"]}', 'TAG': 'v5.3.0',
               'RUNNER_OS': runner_os, 'RUNNER_TEMP': str(self.root), 'PYTHON': sys.executable,
               'INSTALLER': self.installer.name, 'GITHUB_REPOSITORY': 'o/r', 'FAKE_NEW': new,
               'FAKE_LATEST_BODY': latest_body}
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', BODY], cwd=self.checkout, env=env,
                                capture_output=True, text=True)
        out = result.stdout + result.stderr
        print(f'  {label}: exit {result.returncode}\n' + ''.join(f'    {line}\n' for line in out.splitlines()), flush=True)
        self.assertEqual(result.returncode == 0, expected == 0, out)
        return out

    def test_1_mac_frontend_change_with_no_record_is_refused(self):
        out = self.ship('macOS, frontend/ changed, no record: refused', 1, self.change('frontend/src/App.tsx'))
        self.assertIn('no readable E2E record', out)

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
        self.record(steps={**steps, 'open': {'result': 'pass', 'screenshot': '../../README.md'}}, tester=True,
                    date='Dec 11')
        out = self.ship('a screenshot outside the record folder, tester not text, bad date: refused', 1, new)
        for text in ('step open screenshot', 'tester is missing', 'date is'):
            self.assertIn(text, out)

    def test_complete_record_passes(self):
        self.record()
        out = self.ship('a complete passing record: published', 0, self.change('src/estimator/application/api.py'))
        self.assertIn('fresh install passed every step', out)

    def test_no_frontend_change_needs_no_record(self):
        out = self.ship('only engine and Windows paths changed: no record needed', 0,
                        self.change('src/estimator/engine/rules.py', 'scripts/install_windows_app.ps1'))
        self.assertIn('no front-end change for macos, record not required', out)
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
        out = self.ship('the same range on Linux: no record needed', 0, self.git('rev-parse', 'HEAD'), runner_os='Linux')
        self.assertIn('no front-end change for linux', out)
        out = self.ship('frontend/ on Linux, no record: refused', 1, self.change('frontend/x.ts'), runner_os='Linux')
        self.assertIn('E2E record (linux): no readable E2E record', out)

    def test_unknown_range_means_required(self):
        new = self.change('README.md')
        self.ship('last Latest names no commit: refused', 1, new, latest_body='Takeoff Pal 5.2.0')
        self.ship('last Latest commit not in the clone: refused', 1, new, latest_body=f'Estimator {"a" * 40}')
        self.ship('draft names no commit: refused', 1, '')

    def test_ship_runs_it_on_every_leg_before_publish(self):
        check = SHIP['jobs']['check']
        names = [s.get('name') for s in check['steps']]
        step = check['steps'][names.index(STEP_NAME)]
        self.assertNotIn('if', step)
        self.assertLess(names.index('Estimator at combo/v5.2.0'), names.index(STEP_NAME))
        self.assertLess(names.index(STEP_NAME), names.index('Release gate'))  # before any of the draft's code runs
        self.assertEqual(len(check['strategy']['matrix']['include']), 3)
        self.assertEqual(SHIP['jobs']['publish']['needs'], 'check')


if __name__ == '__main__':
    unittest.main(verbosity=2)
