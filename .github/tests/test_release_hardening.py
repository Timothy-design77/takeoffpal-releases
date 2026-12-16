"""Airgap, pre-release isolation, rollback workflow, staged-rollout note checks, mixed-trade PDF fixture,
and Linux relaunch check regression tests; Linux or macOS, no secrets, no network.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_release_hardening.py
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
        check_text = json.dumps(WORKFLOWS['ship']['jobs']['check'])
        self.assertNotIn('RELEASES_DEPLOY_KEY', check_text)

    def test_build_runs_in_build_env_and_triggers_3os_preflight(self):
        build = WORKFLOWS['build']
        self.assertEqual(build['jobs']['linux']['environment'], 'build')
        self.assertEqual(build['jobs']['windows']['environment'], 'build')
        preflight = build['jobs']['preflight']
        self.assertEqual(preflight['uses'], './.github/workflows/install-test.yml')
        self.assertEqual(set(preflight['needs']), {'draft', 'mac'})
        self.assertIn('workflow_call', WORKFLOWS['install-test'][True])

    def test_prerelease_channel_is_isolated_from_latest_and_update_feed(self):
        pre = WORKFLOWS['prerelease']
        self.assertEqual(pre['jobs']['verify']['environment'], 'build')
        self.assertNotIn('environment', pre['jobs']['publish-prerelease'])
        raw = RAW['prerelease']
        self.assertNotIn('RELEASES_DEPLOY_KEY', json.dumps(pre))
        self.assertNotIn('secrets.RELEASES_DEPLOY_KEY', raw)
        self.assertIn('--prerelease --latest=false', raw)
        self.assertIn('test-v[0-9]+\\.[0-9]+\\.[0-9]+-rc[0-9]+', raw)
        self.assertIn('latest.json', raw)
        self.assertIn('latest_before', raw)
        self.assertIn('latest_after', raw)

    def test_all_estimator_clones_are_single_branch_combo(self):
        for name in ('build', 'ship', 'prerelease', 'windows-sign'):
            self.assertIn('--single-branch --branch combo/v5.2.0', RAW[name], f'{name}.yml missing single-branch combo clone')

    def test_site_health_watches_both_ship_and_rollback(self):
        wf_run = WORKFLOWS['site-health'][True]['workflow_run']
        self.assertEqual(set(wf_run['workflows']), {'Ship', 'Rollback'})


class RollbackWorkflowTests(unittest.TestCase):
    VERIFY_STEP = WORKFLOWS['rollback']['jobs']['rollback']['steps'][0]['run']
    SWITCH_STEP = WORKFLOWS['rollback']['jobs']['rollback']['steps'][1]['run']

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'bin').mkdir()
        self.state = self.root / 'state.json'
        self.state.write_text(json.dumps({
            'latest': 'v5.3.0',
            'releases': {
                'v5.2.0': {
                    'isDraft': False,
                    'isPrerelease': False,
                    'assets': [
                        {'name': n} for n in (
                            'TakeoffPal-Setup.exe', 'TakeoffPal-Setup.exe.sha256',
                            'TakeoffPal-Mac-arm64.dmg', 'TakeoffPal-Mac-arm64.dmg.sha256',
                            'TakeoffPal-Linux-x86_64.AppImage', 'TakeoffPal-Linux-x86_64.AppImage.sha256',
                            'TakeoffPal-Linux-x86_64.tar.gz',
                        )
                    ],
                },
                'v5.3.0': {'isDraft': False, 'isPrerelease': False, 'assets': []},
                'v5.3.1': {'isDraft': True, 'isPrerelease': False, 'assets': []},
                'v5.1.0': {'isDraft': False, 'isPrerelease': True, 'assets': []},
            },
        }))
        gh = self.root / 'bin/gh'
        gh.write_text(f'''#!{sys.executable}
import json, sys
from pathlib import Path
state = json.loads(Path({str(self.state)!r}).read_text())
args = sys.argv[1:]
if args[0] == 'release' and args[1] == 'view':
    # gh release view [TAG] -R ...
    tag = args[2] if len(args) > 2 and not args[2].startswith('-') else state['latest']
    if tag not in state['releases']:
        sys.exit(1)
    if '--jq' in args and '.tagName' in args:
        print(tag)
    else:
        print(json.dumps(state['releases'][tag]))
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
        curl.write_text('#!/bin/sh\nprintf 200\n')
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

    def test_valid_rollback_restores_latest(self):
        code, out, summary = self.run_rollback('v5.2.0', 'Mac crash on startup')
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(self.state.read_text())['latest'], 'v5.2.0')
        self.assertIn('Latest restored to `v5.2.0`', summary)
        self.assertIn('Rolled back from:** `v5.3.0`', summary)

    def test_invalid_rollback_targets_are_refused(self):
        for bad_tag, reason, expected_msg in (
            ('test-v5.2.0-rc1', 'x', 'target_tag must be vX.Y.Z'),
            ('v5.2.0', '   ', 'reason must not be blank'),
            ('v5.3.0', 'x', 'already Latest'),
            ('v5.3.1', 'x', 'published production release'),
            ('v5.1.0', 'x', 'published production release'),
        ):
            code, out, _ = self.run_rollback(bad_tag, reason)
            self.assertEqual(code, 1, f'{bad_tag}: expected failure, got {out}')
            self.assertIn(expected_msg, out)


class StagedRolloutValidationTests(unittest.TestCase):
    PUBLISH_STEP = next(
        s['run'] for s in WORKFLOWS['ship']['jobs']['publish']['steps']
        if s.get('name') == 'Push the release tag and publish the draft as Latest'
    )

    def extract_validator(self) -> str:
        match = re.search(r"python3 -I - .*?<<'EOF'\n(.*?)\nEOF", self.PUBLISH_STEP, re.S)
        self.assertIsNotNone(match)
        return match.group(1)

    def run_validator(self, note: dict) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'TakeoffPal-Setup.exe.sha256').write_text('a' * 64 + '  TakeoffPal-Setup.exe\n')
            (root / 'latest.json').write_text(json.dumps(note))
            return subprocess.run(
                [sys.executable, '-I', '-c', self.extract_validator(), str(root), 'o/r', 'v5.3.0'],
                cwd=REPO,
                capture_output=True,
                text=True,
            )

    def test_valid_and_invalid_rollout_schedules(self):
        base = {
            'sequence': 12,
            'windows': {'url': 'https://github.com/o/r/releases/download/v5.3.0/TakeoffPal-Setup.exe', 'sha256': 'a' * 64},
        }
        good = {**base, 'rollout': {
            'start_utc': '2026-12-16T18:00:00Z',
            'stages': [{'hours': 0, 'percent': 10}, {'hours': 24, 'percent': 50}, {'hours': 72, 'percent': 100}],
        }}
        res = self.run_validator(good)
        self.assertEqual(res.returncode, 0, res.stderr)
        for bad_rollout in (
            {'start_utc': 'not-a-date', 'stages': [{'hours': 0, 'percent': 100}]},
            {'start_utc': '2026-12-16T18:00:00Z', 'stages': []},
            {'start_utc': '2026-12-16T18:00:00Z', 'stages': [{'hours': 24, 'percent': 50}, {'hours': 12, 'percent': 100}]},
            {'start_utc': '2026-12-16T18:00:00Z', 'stages': [{'hours': 0, 'percent': 50}, {'hours': 24, 'percent': 10}]},
            {'start_utc': '2026-12-16T18:00:00Z', 'stages': [{'hours': 0, 'percent': 120}]},
        ):
            res = self.run_validator({**base, 'rollout': bad_rollout})
            self.assertNotEqual(res.returncode, 0, f'expected failure for {bad_rollout}')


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

    def test_linux_page_started_requires_fresh_session_start_on_relaunch(self):
        # Regression check for PR #30 P2 finding: stale session.start from launch 2 must not satisfy launch 3.
        linux_src = (REPO / '.github/own-window/linux.py').read_text(encoding='utf-8')
        self.assertIn('starts_before_relaunch = session_starts()', linux_src)
        self.assertIn('page_started(3, previous_starts=starts_before_relaunch, minimum=2)', linux_src)
        self.assertIn('needed = max(previous_starts + 1, minimum)', linux_src)


if __name__ == '__main__':
    unittest.main(verbosity=2)
