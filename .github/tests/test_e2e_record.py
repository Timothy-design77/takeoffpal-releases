"""Ship's exact desktop E2E record step and publish recheck; the same checker retains the web path gate.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_e2e_record.py

Uses temporary files and a stub GitHub CLI; no secrets and no release actions."""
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
STEP_NAME = 'Fresh-install E2E record - required for every platform'
BODY = next(s for s in SHIP['jobs']['check']['steps'] if s.get('name') == STEP_NAME)['run']
STEPS = ['download', 'install', 'open', 'sign_in', 'sign_in_return', 'paste_right_click', 'library_ready',
         'folder_access', 'folder_denied_recovery', 'plan_upload', 'plan_drop', 'estimate_review', 'save_reopen', 'export']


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

    def tearDown(self):
        self.temp.cleanup()

    def record(self, platform='macos', **override):
        folder = self.checkout / 'e2e/v5.3.0'
        folder.mkdir(parents=True, exist_ok=True)
        steps = {}
        for name in STEPS:
            (folder / f'{platform}-{name}.png').write_bytes(b'png')
            steps[name] = {'result': 'pass', 'screenshot': f'{platform}-{name}.png'}
        record = {'installer_sha256': hashlib.sha256(self.installer.read_bytes()).hexdigest(), 'fresh_install': True,
                  'used_workarounds': False, 'result': 'pass', 'machine': 'MacBook Air M2, new user "fresh"',
                  'tester': 'Codex screen work', 'date': '2026-12-11', 'steps': steps}
        record.update(override)
        (folder / f'{platform}.json').write_text(json.dumps(record))
        return folder

    def ship(self, label, expected, new, runner_os='macOS'):
        """new: the commit in the build's own build-manifest.json (None: no manifest)."""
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

    def test_every_desktop_lane_requires_its_own_record(self):
        new = 'a' * 40
        self.record()  # A passing record on one OS must never satisfy another.
        for platform, os_name in (('windows', 'Windows'), ('macos', 'macOS'), ('linux', 'Linux')):
            with self.subTest(platform=platform):
                folder = self.checkout / 'e2e/v5.3.0'
                (folder / f'{platform}.json').unlink(missing_ok=True)
                out = self.ship(f'{platform}, no record: refused', 1, new, runner_os=os_name)
                self.assertIn(f'E2E record ({platform}): no readable E2E record', out)
                self.record(platform)
                self.assertIn('fresh install passed every step',
                              self.ship(f'{platform}, passing record: accepted', 0, new, runner_os=os_name))
        self.assertEqual((self.root / 'verified/commit').read_text().strip(), new)

    def test_record_falls_short(self):
        new = 'a' * 40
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
        for name in STEPS:
            with self.subTest(missing_step=name):
                self.record(steps={k: v for k, v in steps.items() if k != name})
                self.assertIn(f'step {name} is missing', self.ship(f'a missing {name}: refused', 1, new))
        for label, override, text in (('not fresh', {'fresh_install': False}, 'fresh_install is not true'),
                                      ('failed overall', {'result': 'fail'}, "result is 'fail'"),
                                      ('no machine', {'machine': ''}, 'machine is missing'),
                                      ('blank tester', {'tester': ' '}, 'tester is missing'),
                                      ('tester not text', {'tester': True}, 'tester is missing'),
                                      ('no date', {'date': None}, 'date is missing')):
            with self.subTest(label):
                self.record(**override)
                self.assertIn(text, self.ship(f'{label}: refused', 1, new))

    def test_evidence_must_be_this_release_own_files(self):
        new = 'a' * 40
        folder = self.record()
        steps = json.loads((folder / 'macos.json').read_text())['steps']
        (folder.parent / 'README.md').write_text('not a screenshot')
        (folder.parent / 'v5.2.9').mkdir()
        (folder.parent / 'v5.2.9/macos-open.png').write_bytes(b'png')
        for file in ('../README.md', '../v5.2.9/macos-open.png', '', '.'):
            with self.subTest(screenshot=file):
                self.record(steps={**steps, 'open': {'result': 'pass', 'screenshot': file}})
                self.assertIn('step open screenshot', self.ship(f'screenshot {file!r}: refused', 1, new))
        self.record()
        (folder / 'macos-open.png').unlink()
        (folder / 'macos-open.png').symlink_to('macos-install.png')
        self.assertIn('step open screenshot', self.ship('a screenshot that is a link: refused', 1, new))
        shutil.rmtree(folder.parent / 'v5.2.9')
        self.record()
        folder.rename(folder.parent / 'v5.2.9')  # a complete passing record, but of another tag
        self.assertIn('no readable E2E record', self.ship('only another tag has a record: refused', 1, new))
        folder.symlink_to('v5.2.9')
        self.assertIn('is a link', self.ship('this tag is a link to another tag\'s record: refused', 1, new))

    def test_build_manifest_is_required(self):
        self.record()
        self.ship('no build-manifest.json in the gate unpack: refused', 1, None)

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
