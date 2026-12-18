"""Local release rehearsals. Only git runs for real, in temporary repositories."""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import auto_publish as a
import estimator_gate as g

TAG, SHA, HEAD, BASE = 'v5.2.2', 'a' * 40, 'b' * 40, 'c' * 40
TIM = 'Timothy-design77'
REPO = TIM + '/takeoffpal-releases'
NAMES = ['TakeoffPal-Setup.exe', 'TakeoffPal-Mac-arm64.dmg', 'TakeoffPal-Linux-x86_64.AppImage']
FILES = NAMES + [n + '.sha256' for n in NAMES] + ['TakeoffPal-Linux-x86_64.tar.gz']

def asset(name):
    return dict(name=name, state='uploaded', size=len(name), digest='sha256:' + hashlib.sha256(name.encode()).hexdigest())

def release(tag=TAG, rid=2, draft=True):
    return dict(id=rid, tag_name=tag, body=f'Estimator {SHA} (combo/v5.2.0)', draft=draft,
                prerelease=False, immutable=not draft, assets=list(map(asset, FILES)))

class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(tmp))
        self.enterContext(patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT='outputs',
                                    GITHUB_STEP_SUMMARY='summary', GITHUB_EVENT_NAME='schedule',
                                    GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1', GITHUB_SHA=HEAD))
        self.api = self.enterContext(patch.object(a, 'api'))

    def git(self, *args):
        return a.git('-c', 'user.name=t', '-c', 'user.email=t@t', *args)

    def red(self, func, *args):
        Path('summary').unlink(missing_ok=True)
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(a.main(lambda: func(*args)), 1)
        self.assertIn('::error::', log.getvalue())
        self.assertNotIn('Release check failed (', log.getvalue())
        return Path('summary').read_text()

class Evidence(Sandbox):
    def setUp(self):
        super().setUp()
        self.folder = Path('e2e') / TAG
        self.folder.mkdir(parents=True)
        self.path = self.folder / 'macos.json'
        self.data = json.loads((HERE.parent / 'e2e/README.md').read_text().split('```json')[1].split('```')[0])
        self.data.update(installer_sha256='d' * 64, machine='Mac did not fail', date='2026-12-18')
        self.installers = dict(windows='e' * 64, macos='d' * 64, linux='f' * 64)
        for step in self.data['steps'].values():
            (self.folder / step['screenshot']).write_text(step['screenshot'])
        self.path.write_text(json.dumps(self.data))

    @patch.object(a, 'provenance')
    def test_exact_schema_even_for_optional_and_stale_records(self, proof):
        self.assertEqual(a.records(TAG, self.installers), ['macos'])
        for change in [dict(result='failed_to_open'), dict(fresh_install=1), dict(used_workarounds=True),
                       dict(tester=''), dict(passed=False), dict(error=''), dict(date='yesterday'), dict(steps={}),
                       dict(result='FAIL_CRASH', installer_sha256='0' * 64)]:
            self.path.write_text(json.dumps(self.data | change))
            self.assertRaises(a.Blocked, a.records, TAG, self.installers)
        self.path.write_text(json.dumps(self.data | dict(installer_sha256='0' * 64)))
        self.assertEqual(a.records(TAG, self.installers), [])

    @patch.object(a, 'provenance')
    def test_nested_veto_duplicate_and_malformed_json(self, proof):
        raw = json.dumps(self.data)
        for bad in ['{', raw.replace('{', '{"result":"fail",', 1),
                    raw.replace('"open": {', '"open": {"result":"fail",'),
                    raw.replace('"open": {', '"open": {"passed":false,'),
                    raw.replace('"open": {', '"open": {"error":"crash",'),
                    raw.replace('"open": {"result": "pass"', '"open": {"result": "failed_to_open"')]:
            self.path.write_text(bad)
            self.assertRaises(a.Blocked, a.records, TAG, self.installers)

    @patch.object(a, 'provenance')
    def test_unique_nonempty_contained_real_screenshots(self, proof):
        shot = self.folder / 'macos-open.png'
        for content in ['', 'macos-install.png']:
            shot.write_text(content)
            self.assertRaises(a.Blocked, a.records, TAG, self.installers)
        shot.unlink()
        Path('external.png').write_text('outside')
        shot.symlink_to(Path('external.png').absolute())
        self.assertRaises(a.Blocked, a.records, TAG, self.installers)
        self.data['steps']['open']['screenshot'] = '../../external.png'
        self.path.write_text(json.dumps(self.data))
        self.assertRaises(a.Blocked, a.records, TAG, self.installers)
        self.path.unlink()
        self.path.symlink_to('absent')
        self.assertRaises(a.Blocked, a.records, TAG, self.installers)

    def test_actual_first_parent_merge_and_later_screenshot_swap(self):
        for cmd in ['init -q -b main', 'commit -qm base --allow-empty', 'switch -qc proof', 'add e2e',
                    'commit -qm proof', 'switch -q main', 'merge -q --no-ff proof -m merge']:
            self.git(*cmd.split())
        sha = self.git('rev-parse', 'HEAD')
        pr = dict(user=dict(login=TIM), merged_by=dict(login=TIM), merged_at='today',
                  base=dict(ref='main', repo=dict(full_name=REPO)))
        signature = dict(verified=True, reason='valid')
        commit = dict(author=dict(login=TIM), committer=dict(login='web-flow'), commit=dict(verification=signature))
        answers = {f'commits/{sha}': commit, f'commits/{sha}/pulls': [dict(number=1)], 'pulls/1': pr}
        self.api.side_effect = answers.__getitem__
        self.assertEqual(a.records(TAG, self.installers), ['macos'])
        self.assertEqual(self.api.call_count, 3)
        for field, key, bad in [(signature, 'verified', False), (signature, 'reason', 'invalid'),
                                (pr, 'merged_at', None), (pr['user'], 'login', 'other'),
                                (pr['merged_by'], 'login', 'other'), (pr['base'], 'ref', 'other'),
                                (answers, f'commits/{sha}/pulls', [{}, {}])]:
            with patch.dict(field, {key: bad}), self.assertRaises(a.Blocked):
                a.records(TAG, self.installers)
        (self.folder / 'macos-install.png').write_text('swap')
        self.git('commit', '-qam', 'new screenshot')
        answers['commits/' + self.git('rev-parse', 'HEAD')] = dict(commit=dict(verification=dict(verified=False)))
        self.assertRaises(a.Blocked, a.records, TAG, self.installers)

class Release(Sandbox):
    def setUp(self):
        super().setUp()
        self.old, self.draft = release('v5.2.1', 1, False), release()
        self.rows, self.runs, self.statuses = [self.draft], [], []
        self.main_sha = HEAD
        self.git('init', '-q')
        self.git('commit', '-qm', 'old', '--allow-empty')
        self.git('tag', '-a', 'v5.2.1', '-m', 'Estimator ' + BASE)
        self.anchor = self.git('rev-parse', 'HEAD')
        self.api.side_effect = self.answer
        self.curl = self.enterContext(patch.object(a, 'curl', return_value=('200', '')))

    def answer(self, path, *args):
        if path == 'statuses/' + self.anchor:
            status = dict(arg.split('=', 1) for arg in args if '=' in arg)
            status.update(creator=dict(login='github-actions[bot]'))
            self.statuses.append(status)
            return status
        return {'releases/latest': self.old, 'releases?per_page=100': [self.rows],
                'actions/workflows/ship.yml/runs?per_page=100': [dict(workflow_runs=self.runs)],
                f'commits/{self.anchor}/statuses?per_page=100': [[], self.statuses],
                'git/ref/heads/main': dict(object=dict(sha=self.main_sha))}[path]

    def test_highest_unique_and_floor(self):
        old = release('v5.2.0', 1, False)
        rows = [release(x) for x in ['v5.2.1', 'build-deadbeef', 'v5.3.0-rc', 'v05.2.3']]
        self.assertIsNone(a.candidate(rows + [release() | dict(prerelease=True)], old))
        self.assertIsNone(a.candidate([release()], release('v6.0.0', 3, False)))
        self.assertEqual(a.candidate([release('v5.10.1'), release()], old)['tag_name'], 'v5.10.1')
        self.assertRaises(a.Blocked, a.candidate, [release(), release(draft=False)], old)

    def test_exact_assets_and_build_source(self):
        for bad in [dict(size=0), dict(state='new'), dict(digest=None), dict(name='extra')]:
            with patch.dict(self.draft['assets'][0], bad), self.assertRaises(a.Blocked):
                a.find()
        self.draft['assets'].append(asset('latest.json'))
        self.assertRaises(a.Blocked, a.find)
        self.draft['assets'].append(asset('latest.json.sig'))
        self.assertEqual(a.find()['pins']['commit'], SHA)
        for body in ['', 'Estimator bad', f'Estimator {SHA}\nEstimator {SHA}']:
            with patch.dict(self.draft, body=body), self.assertRaises(a.Blocked):
                a.find()

    def test_preflight_only_heads_previous_and_handles_lightweight_tag(self):
        self.assertEqual(a.find()['base'], BASE)
        self.assertCountEqual([call.args for call in self.curl.call_args_list],
            [(f'https://github.com/{REPO}/releases/download/v5.2.1/{name}', '--location', '--head') for name in FILES])
        self.git('tag', '-f', 'v5.2.1')
        self.assertFalse(a.find()['base'])
        self.curl.return_value = ('404', '')
        self.assertRaises(a.Blocked, a.find)
        self.assertRaises(a.Blocked, a.public, self.old | dict(immutable=False))

    def test_no_draft_or_active_ship(self):
        s = a.find()
        with patch.object(self, 'rows', []):
            self.assertIsNone(a.find())
        for status in ['queued', 'in_progress', 'waiting', 'requested', 'pending']:
            self.runs[:] = [dict(status=status)]
            self.assertIsNone(a.find())
            self.assertRaises(a.Blocked, a.reserve, s)

    def test_two_attempts_across_pages_then_manual_or_new_evidence(self):
        s = a.find()
        a.reserve(s)
        a.reserve(a.find())
        self.assertEqual(len(self.statuses), 2)
        self.assertIn('ok=true', Path('outputs').read_text())
        self.assertEqual(self.statuses[0]['description'], 'run 123')
        self.assertRegex(self.statuses[0]['context'], '^ship/attempt/[0-9a-f]{64}$')
        self.assertIsNone(a.find())
        self.assertRaises(a.Blocked, a.reserve, s)
        with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch'):
            a.reserve(a.find())
        for change in [dict(body='Estimator ' + HEAD), dict(assets=[asset(n) | dict(size=100) for n in FILES])]:
            with patch.dict(self.draft, change):
                self.assertNotEqual(a.find()['key'], s['key'])
        path = Path('e2e') / TAG
        path.mkdir(parents=True)
        (path / 'proof.png').touch()
        self.git('add', '.')
        self.git('commit', '-qm', 'new evidence')
        self.assertNotEqual(a.find()['key'], s['key'])

    def test_failed_or_unconfirmed_write_never_emits_ok(self):
        s = a.find()
        for result in [a.Unavailable('timeout'), {}]:
            post = Mock(side_effect=[result])
            self.api.side_effect = lambda path, *args: (post() if path.startswith('statuses/') else self.answer(path))
            self.red(a.reserve, s)
            post.assert_called_once()
            self.assertFalse(Path('outputs').exists())

    def test_downloads_three_commits_and_fresh_gate(self):
        pins = a.find()['pins']
        Path('again').mkdir()
        for name in FILES:
            Path('again', name).write_text(name)
        for i in range(3):
            leg = Path(f'verified/verified-{i}')
            leg.mkdir(parents=True)
            (leg / 'commit').write_text(SHA + '\n')
        with patch('time.time', return_value=1000), patch.dict(os.environ, GATE_AT='880'):
            a.pre_publish(pins)
            for env in [dict(GITHUB_RUN_ATTEMPT='2'), dict(GATE_AT='879'), dict(GATE_AT='1001')]:
                with patch.dict(os.environ, env), self.assertRaises(a.Blocked):
                    a.pre_publish(pins)
            for path in [Path('again', FILES[0]), leg / 'commit']:
                original = path.read_bytes()
                path.write_text(HEAD)
                self.assertRaises(a.Blocked, a.pre_publish, pins)
                path.write_bytes(original)
            (leg / 'commit').unlink()
            self.assertRaises(a.Blocked, a.pre_publish, pins)

    def test_reserve_and_push_recheck_pins(self):
        s = a.find()
        for obj, change in [(self.old, dict(id=9)), (self.draft, dict(id=8)), (self.draft, dict(draft=False)),
                            (self.draft, dict(body='Estimator ' + HEAD)), (self.draft['assets'][0], dict(size=999))]:
            with patch.dict(obj, change), self.assertRaises(a.Blocked):
                a.reserve(s)
        self.main_sha = BASE
        self.assertRaises(a.Blocked, a.reserve, s)
        self.assertEqual(self.statuses, [])

class Delivery(Sandbox):
    def setUp(self):
        super().setUp()
        self.old, self.latest = release('v5.2.1', 1, False), release(draft=False)
        self.s = dict(pins=a.pins(release(), self.old), previous=a.public(self.old))
        self.sleep = self.enterContext(patch('time.sleep'))
        self.curl = self.enterContext(patch.object(a, 'curl', side_effect=self.download))
        self.problem = None
        self.api.side_effect = self.answer

    def answer(self, path, *args):
        if path == 'releases/latest':
            return self.latest
        self.assertEqual(path, 'releases/1')
        if args:
            self.assertEqual(self.latest['id'], 2)
            self.assertEqual(args, ('-X', 'PATCH', '-f', 'make_latest=true'))
            self.latest = self.old
        return self.old

    def download(self, url, *args):
        name = url.split('/')[-1]
        if '/latest/' in url:
            tag = 'v5.1.0' if self.problem == 'stale' else self.latest['tag_name']
            return '302', url.replace('latest/download', 'download/' + tag)
        if TAG in url and self.problem in ('404', '410', '503'):
            return self.problem, ''
        data = name if TAG not in url else {'short': 'x', 'corrupt': name.upper()}.get(self.problem, name)
        Path(args[args.index('--output') + 1]).write_text(data)
        return '200', ''

    def test_public_bytes_and_retry(self):
        self.curl.side_effect = a.Unavailable('timeout')
        self.sleep.side_effect = lambda _: setattr(self.curl, 'side_effect', self.download)
        a.verify_or_rollback(self.s, True)
        self.assertEqual(self.curl.call_count, 15)
        self.assertEqual(self.latest['id'], 2)

    def test_latest_id_and_ship_result(self):
        self.latest = self.old
        a.verify_or_rollback(self.s, False)
        self.red(a.verify_or_rollback, self.s, True)
        self.curl.assert_not_called()

    def test_inconclusive_never_rolls_back(self):
        for self.problem in ['503', 'stale']:
            self.red(a.verify_or_rollback, self.s, True)
        self.curl.side_effect = a.Unavailable('timeout')
        self.red(a.verify_or_rollback, self.s, True)
        self.assertFalse(any('PATCH' in c.args for c in self.api.call_args_list))

    def test_confirmed_bad_even_after_failed_ship_restores_and_fails_loudly(self):
        for self.problem, change in [('404', {}), ('410', {}), ('short', {}), ('corrupt', {}), ('', dict(immutable=False)),
                                     ('', dict(assets=[])), ('', dict(assets=self.old['assets'] + [asset('extra')]))]:
            self.latest = release(draft=False) | change
            self.assertIn('Takeoff Pal rollback — v5.2.2 -> v5.2.1', self.red(a.verify_or_rollback, self.s, False))
            self.assertIs(self.latest, self.old)
            self.assertIn('/download/v5.2.1/', self.curl.call_args.args[0])

    def test_rollback_waits_for_restored_links_and_reports_uncertainty(self):
        self.problem = '404'
        self.curl.side_effect = lambda *args: ('503', '') if self.latest is self.old else self.download(*args)
        self.assertIn('rollback — v5.2.2 -> v5.2.1 (unconfirmed)', self.red(a.verify_or_rollback, self.s, True))
        self.assertEqual(self.sleep.call_count, 6)

    def test_predecessor_and_last_moment_id_guard(self):
        self.problem = '404'
        for obj, change in [(self.old, dict(immutable=False)), (self.old['assets'][0], dict(size=42))]:
            with patch.dict(obj, change):
                self.red(a.verify_or_rollback, self.s, True)
        def moved(url, *args):
            if 'v5.2.1' in url:
                self.latest = release('v6.0.0', 3, False)
            return self.download(url, *args)
        self.curl.side_effect = moved
        self.red(a.verify_or_rollback, self.s, True)
        self.assertFalse(any('PATCH' in c.args for c in self.api.call_args_list))

class Estimator(Sandbox):
    def test_trusted_full_head_and_last_unambiguous_pass(self):
        def comment(who, when, verdict='PASS', author=TIM, sha=HEAD):
            return dict(user=dict(login=author), created_at=str(when), body=f'{who} on {sha}: VERDICT: {verdict}')
        first, neon = comment('Astra 6.3 xhigh', 1), comment('Gemini 4 Neon', 3, author='bentelega2020')
        for pair in [[first, neon], [comment('Codex', 2), neon], [comment('Astra', 0, 'FAIL'), first, neon]]:
            self.assertFalse(g.reviews(pair, HEAD))
        for bad in [[first], [neon], [neon, comment('Codex', 4)], [first, comment('Neon', 1)],
                    [first, comment('Neon', 2, author='other')], [first, comment('Neon', 2, sha=SHA)],
                    [first, neon, comment('Security', 2, 'BLOCK')], [first, neon | dict(state='DISMISSED')]]:
            self.assertTrue(g.reviews(bad, HEAD))

    def test_required_actions_and_all_other_ci_and_statuses(self):
        checks = [dict(id=i, head_sha=SHA, name=n, app=dict(slug='github-actions'), status='completed',
                       conclusion='success') for i, n in enumerate(['repository-ci', 'frontend-ci', 'change-form',
                                                                 'windows-installer-ci'])]
        pages = self.enterContext(patch.object(g, 'pages', return_value=[dict(total_count=4, check_runs=checks)]))
        statuses = self.enterContext(patch.object(g, 'items', return_value=[]))
        self.assertFalse(g.ci_problems(SHA, HEAD, self.fail))
        for change in [dict(app={}), dict(name='other'), dict(status='queued'), dict(conclusion='skipped')]:
            with patch.dict(checks[0], change):
                self.assertTrue(g.ci_problems(SHA, HEAD, self.fail))
        for state in ['pending', 'failure']:
            statuses.return_value = [dict(context='other', state=state)]
            self.assertTrue(g.ci_problems(SHA, HEAD, self.fail))
        pages.return_value[0]['total_count'] += 1
        self.assertRaises(a.Blocked, g.checks, SHA)

    def test_first_parent_single_merged_pr_and_tree_equal_fallback(self):
        pr = dict(merged_at='now', merge_commit_sha=SHA, head=dict(sha=HEAD), number=10,
                  base=dict(ref=g.LINE, repo=dict(full_name=g.REPO)))
        self.assertEqual(g.merged_pr(SHA, [BASE, HEAD], [pr]), (10, HEAD))
        for prs in [[], [pr, pr], [pr | dict(merged_at=None)]]:
            self.assertRaises(a.Blocked, g.merged_pr, SHA, [BASE], prs)
        h = g.History('.')
        self.enterContext(patch.object(g, 'items', side_effect=lambda path: [pr] if path.endswith('/pulls') else []))
        self.enterContext(patch.object(g, 'reviews', return_value=[]))
        checks = [dict(name=n, app=dict(slug='github-actions'), status='completed', conclusion='success')
                  for n in g.REQUIRED]
        self.enterContext(patch.object(g, 'checks', side_effect=lambda sha: checks if sha == HEAD else []))
        for history, trees in [(BASE, 'x\nx'), (SHA, 'x\ny')]:
            h.git = Mock(side_effect=[history.encode(), f'{BASE} {HEAD}'.encode(), trees.encode()])
            self.assertRaises(a.Blocked, h.verify, BASE, SHA, SHA)
        h.git = Mock(side_effect=[SHA.encode(), f'{BASE} {HEAD}'.encode(), b'x\nx'])
        self.assertIsNone(h.verify(BASE, SHA, SHA))

    def test_only_missing_touched_platforms_wait_for_tim(self):
        s = dict(pins=dict(tag=TAG), records=['linux'], installers=dict.fromkeys(['windows', 'macos', 'linux'], HEAD))
        g.decide(s, ['ship/engine.py', 'scripts/linux_ui.py'])
        for paths in [None, ['frontend/view.ts'], ['ship/mac/ui']]:
            message = self.red(g.decide, s, paths)
            for value in ["Waiting on Tim's hands-on test: " + TAG, NAMES[1], HEAD]:
                self.assertIn(value, message)
            self.assertEqual(NAMES[0] in message, paths != ['ship/mac/ui'])
            self.assertNotIn(NAMES[2], message)

def workflow(name):
    return yaml.safe_load((HERE / f'workflows/{name}.yml').read_text())

class Wiring(unittest.TestCase):
    def test_triggers_and_distinct_concurrency(self):
        auto, ship = workflow('auto-publish'), workflow('ship')
        self.assertEqual(auto[True], dict(workflow_run=dict(workflows=['Build'], branches=['main'], types=['completed']),
            push=dict(branches=['main'], paths=['e2e/**']), schedule=[dict(cron='*/10 * * * *')], workflow_dispatch=None))
        lock = {'group': 'ship-publish', 'cancel-in-progress': False}
        self.assertEqual(auto['concurrency'], lock | dict(group='auto-publish'))
        self.assertEqual(ship['concurrency'], 'ship')
        for job in [auto['jobs']['verify'], ship['jobs']['publish']]:
            self.assertEqual(job['concurrency'], lock)
        self.assertEqual(workflow('site-health')[True]['workflow_run']['workflows'], ['Ship', 'Auto publish'])
        mac = str(workflow('mac-sign-selftest'))
        for name in ['.github/*.py', 'test_auto_publish.py', 'auto-publish']:
            self.assertIn(name, mac)

    def test_reservation_and_read_only_gates(self):
        jobs, ship = workflow('auto-publish')['jobs'], workflow('ship')['jobs']
        self.assertEqual(set(jobs), {'find', 'gate', 'reserve', 'ship', 'verify'})
        for guard in [REPO, 'refs/heads/main', 'github.run_attempt']:
            self.assertIn(guard, jobs['find']['if'])
        self.assertEqual(jobs['reserve']['needs'], ['find', 'gate'])
        self.assertEqual(jobs['ship']['uses'], './.github/workflows/ship.yml')
        self.assertEqual(jobs['ship']['permissions']['contents'], 'write')
        self.assertIn('always()', jobs['verify']['if'])
        for name in ['verify', 'ship']:
            self.assertIn("needs.reserve.outputs.ok == 'true'", jobs[name]['if'])
        for gate in [jobs['gate'], ship['gate']]:
            self.assertEqual(gate['environment'], 'release-gate')
            self.assertEqual(gate['permissions'], dict(contents='read'))
            app = next(step['with'] for step in gate['steps'] if step.get('id') == 'estimator')
            self.assertEqual(app['repositories'], 'Estimator')
            self.assertEqual({v for k, v in app.items() if k.startswith('permission-')}, {'read'})
            self.assertEqual('--decide' in str(gate), gate is jobs['gate'])

    def test_direct_dispatch_and_only_main_caller(self):
        ship = workflow('ship')
        self.assertEqual(list(ship[True]['workflow_dispatch']['inputs']), ['tag'])
        pins = ship[True]['workflow_call']['inputs']
        names = {'tag', 'commit', 'release_id', 'assets_digest', 'latest_id'}
        self.assertEqual(set(pins), names)
        self.assertEqual(set(workflow('auto-publish')['jobs']['ship']['with']), names)
        jobs = ship['jobs']
        self.assertEqual(set(jobs), {'check', 'gate', 'publish'})
        self.assertIn(REPO + '/.github/workflows/ship.yml@', jobs['check']['if'])
        self.assertIn(REPO + '/.github/workflows/auto-publish.yml@refs/heads/main', jobs['check']['if'])
        self.assertEqual(jobs['gate']['needs'], 'check')
        self.assertIn('github.workflow_ref', jobs['gate']['if'])
        publish = jobs['publish']
        for check in ["needs.check.result == 'success'", "needs.gate.result == 'success'", "needs.gate.result == 'skipped'"]:
            self.assertIn(check, publish['if'])
        pre, push = publish['steps'][-2:]
        self.assertTrue('pre_publish' in pre['run'] and 'gate' in pre['if'])
        self.assertIn('tag -a "$TAG" -m "Estimator $(cat "$RUNNER_TEMP/commit")"\n', push['run'])
        self.assertLess(push['run'].index('git push'), push['run'].index('PATCH'))
        self.assertIn('releases/$RELEASE_ID', push['run'])
        self.assertIn('gh release edit "$TAG" -R "$GITHUB_REPOSITORY" --draft=false --prerelease=false --latest', push['run'])


if __name__ == '__main__':
    unittest.main()
