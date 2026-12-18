"""Local release gates with stubbed GitHub and download responses."""
import contextlib, hashlib, io, json, os, subprocess, sys, tempfile, unittest, yaml
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import auto_publish as a, estimator_gate as g

TAG, SHA, HEAD, BASE = 'v5.2.2', 'a' * 40, 'b' * 40, 'c' * 40
TIM, REPO = 'Timothy-design77', 'Timothy-design77/takeoffpal-releases'
FILES = sorted(a.FILES)
SHIP, AUTO = [yaml.safe_load((HERE / f'workflows/{name}.yml').read_text()) for name in ('ship', 'auto-publish')]

def release(rid=2, tag=TAG, draft=True):
    assets = [dict(name=n, size=len(n), state='uploaded', digest='sha256:' + hashlib.sha256(n.encode()).hexdigest())
              for n in FILES]
    return dict(id=rid, tag_name=tag, body=f'Estimator {SHA}', draft=draft, prerelease=False, immutable=not draft, assets=assets)

class Release(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(tmp))
        self.enterContext(patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT='outputs', GITHUB_STEP_SUMMARY='summary',
                                    GITHUB_EVENT_NAME='schedule', GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1', GITHUB_SHA=HEAD))
        self.old, self.draft, self.new = release(1, 'v5.2.1', False), release(), release(draft=False)
        self.s = dict(pins=a.pins(self.draft, self.old), previous=a.public(self.old))
        self.replies = {'releases/latest': self.old, 'releases/1': self.old, 'releases/2': self.draft,
                        'releases?per_page=100': [[self.draft]], 'git/ref/heads/main': dict(object=dict(sha=HEAD))}
        self.api = self.enterContext(patch.object(a, 'api', side_effect=lambda path, *args: self.replies[path]))
        self.curl = self.enterContext(patch.object(a, 'curl', return_value=('200', '')))
        self.sleep = self.enterContext(patch('time.sleep'))

    def red(self, func, *args):
        Path('summary').unlink(missing_ok=True)
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(a.main(lambda: func(*args)), 1)
        self.assertRegex(log.getvalue(), r'^::error::(?!Release check failed \()')
        return Path('summary').read_text()

    def test_evidence(self):
        folder = Path('e2e', TAG)
        folder.mkdir(parents=True)
        data = json.loads((HERE.parent / 'e2e/README.md').read_text().split('```json')[1].split('```')[0])
        data.update(installer_sha256='d' * 64, date='2026-12-18')
        for step in data['steps'].values():
            (folder / step['screenshot']).write_text(step['screenshot'])
        tim, sig = dict(login=TIM), dict(verified=True, reason='valid')
        pr = dict(user=tim.copy(), merged_by=tim.copy(), merged_at='now', base=dict(ref='main', repo=dict(full_name=REPO)))
        commit = dict(author=tim, committer=dict(login='web-flow'), commit=dict(verification=sig))
        pulls = f'commits/{SHA}/pulls'
        self.replies.update({f'commits/{SHA}': commit, pulls: [dict(number=1)], 'pulls/1': pr})
        self.enterContext(patch.object(a, 'git', return_value=SHA))
        def records(raw):
            (folder / 'macos.json').write_text(raw)
            return a.records(TAG, dict(macos='d' * 64))
        raw = json.dumps(data)
        self.assertEqual(records(raw), ['macos'])
        self.assertEqual(records(raw.replace('d' * 64, '0' * 64)), [])
        for obj, change in [(commit, dict(author=None)), (commit, dict(committer=None)), (sig, dict(verified=False)),
                            (sig, dict(reason='invalid')), (pr, dict(merged_at=None)), (pr, dict(merged_by=None)),
                            (pr['base'], dict(ref='other')), (pr['user'], dict(login='other')), (self.replies, {pulls: [{}, {}]})]:
            with patch.dict(obj, change):
                self.assertRaises(a.Blocked, records, raw)
        for bad in ['{', raw.replace('{', '{"result":"fail",', 1), raw.replace('"open": {', '"open": {"error":"crash",'),
                    raw.replace('"open": {', '"open": {"result":"fail",'), raw.replace('macos-open.png', './macos-open.png')]:
            self.assertRaises(a.Blocked, records, bad)
        for change in [dict(result='fail', installer_sha256='0' * 64), dict(fresh_install=1), dict(used_workarounds=True),
                       dict(tester=''), dict(passed=False), dict(error=''), dict(date='yesterday'), dict(steps={})]:
            self.assertRaises(a.Blocked, records, json.dumps(data | change))
        for content in ['', 'macos-install.png']:
            (folder / 'macos-open.png').write_text(content)
            self.assertRaises(a.Blocked, records, raw)

    def test_reservation_and_attempt_budget(self):
        statuses, runs = [], []
        self.replies[f'commits/{BASE}/statuses?per_page=100'] = [[], statuses]
        self.replies['actions/workflows/ship.yml/runs?per_page=100'] = [dict(workflow_runs=runs)]
        git = self.enterContext(patch.object(a, 'git', return_value=BASE))
        s = a.find()
        for state in ['queued', 'in_progress', 'waiting', 'requested', 'pending']:
            runs[:] = [dict(status=state)]
            self.assertIsNone(a.find())
            self.assertRaises(a.Blocked, a.reserve, s)
        runs.clear()
        for obj, change in [(self.old, dict(id=9)), (self.draft, dict(id=8)), (self.draft, dict(draft=False)),
                            (self.draft, dict(body='Estimator ' + HEAD)), (self.draft['assets'][0], dict(size=999)),
                            (os.environ, dict(GITHUB_SHA=BASE)), (self.old, dict(immutable=False))]:
            with patch.dict(obj, change):
                self.assertRaises(a.Blocked, a.reserve, s)
                if 'body' in change or 'size' in change:
                    self.assertNotEqual(a.find()['key'], s['key'])
        self.replies['statuses/' + BASE] = {}
        self.red(a.reserve, s)
        self.assertFalse(Path('outputs').exists())
        def api(path, *args):
            if path == 'statuses/' + BASE:
                statuses.append(dict(arg.split('=', 1) for arg in args if '=' in arg))
                return statuses[-1] | dict(creator=dict(login='github-actions[bot]'))
            return self.replies[path]
        self.api.side_effect = api
        a.reserve(s)
        a.reserve(a.find())
        self.assertRegex(statuses[0]['context'], '^ship/attempt/[0-9a-f]{64}$')
        self.assertIn('ok=true', Path('outputs').read_text())
        for args in [(a.find,), (a.reserve, s)]:
            self.assertRegex(self.red(*args), r'v5\.2\.2.*2.*Run workflow')
        self.assertEqual([row['description'] for row in statuses], ['run 123', 'run 123'])
        with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_dispatch'):
            a.reserve(a.find())
        git.side_effect = lambda cmd, *args: HEAD if cmd == 'ls-tree' else BASE
        self.assertNotEqual(a.find()['key'], s['key'])

    def test_pre_publish(self):
        Path('again').mkdir()
        for n in FILES:
            Path('again', n).write_text(n)
        for i in range(3):
            leg = Path(f'verified/verified-{i}/commit')
            leg.parent.mkdir(parents=True)
            leg.write_text(SHA)
        with patch('time.time', return_value=1000), patch.dict(os.environ, GATE_AT='880'):
            a.pre_publish(self.s['pins'])
            self.assertEqual(json.loads(Path('outputs').read_text().removeprefix('snapshot=')), self.s)
            for env in [dict(GITHUB_RUN_ATTEMPT='2'), dict(GATE_AT='879'), dict(GATE_AT='1001')]:
                with patch.dict(os.environ, env):
                    self.assertRaises(a.Blocked, a.pre_publish, self.s['pins'])
            for path in [leg, Path('again', FILES[0])]:
                original = path.read_bytes()
                path.write_text(HEAD)
                self.assertRaises(a.Blocked, a.pre_publish, self.s['pins'])
                path.write_bytes(original)
            leg.unlink()
            self.assertRaises(a.Blocked, a.pre_publish, self.s['pins'])

    def test_rerun_or_manual_publication_never_writes(self):
        self.new['assets'][0]['size'] += 1
        for attempt, draft, latest in [('2', self.draft, self.new), ('2', self.draft, self.old),
                                       ('1', self.new, self.new), ('1', release(draft=False), self.old),
                                       ('1', self.draft, release(3, 'v6.0.0', False))]:
            self.replies.update({'releases/2': draft, 'releases/latest': latest})
            with patch.dict(os.environ, GITHUB_RUN_ATTEMPT=attempt):
                self.red(a.publish, self.s)
        self.assertFalse(any('PATCH' in c.args for c in self.api.call_args_list))
        self.curl.assert_not_called()

    def test_lost_response_and_rollback(self):
        latest, writes = 'releases/latest', []
        def api(path, *args):
            if 'PATCH' in args:
                writes.append([path, *args])
                if path == 'releases/2':
                    raise a.Unavailable('lost response')
                self.replies[latest] = self.old
            return self.replies[path]
        def download(url, *args):
            name = url.split('/')[-1]
            if '/latest/' in url:
                return '302', url.replace('latest/download', 'download/' + self.replies[latest]['tag_name'])
            if TAG in url:
                if name == FILES[0]:
                    return inconclusive, ''
                if name == FILES[1 + (self.sleep.call_count % 2 if mode == 'alternating' else 0)]:
                    return '410', ''
            elif mode == 'race':
                self.replies[latest] = release(3, 'v6.0.0', False)
            Path(args[-1]).write_text(name)
            return '200', ''
        self.api.side_effect, self.curl.side_effect = api, download
        self.red(a.publish, self.s)
        self.assertEqual(self.sleep.call_count, 3)
        self.curl.assert_not_called()
        self.sleep.side_effect = lambda _: self.replies.update({latest: self.new})
        for mode, inconclusive in [('alternating', '503'), ('race', '503'), ('broken', '503'), ('broken', '200')]:
            self.replies[latest], writes = self.old, []
            message = self.red(a.publish, self.s)
            self.assertEqual(writes[0], 'releases/2 -X PATCH -F draft=false -F prerelease=false -f make_latest=true'.split())
            self.assertEqual(writes[1:], ['releases/1 -X PATCH -f make_latest=true'.split()] if mode == 'broken' else [])
            if mode == 'race':
                self.assertIn('Latest moved', message)
            if mode == 'broken':
                self.assertIn('Takeoff Pal rollback — v5.2.2 -> v5.2.1\n', message)
                self.assertIn(FILES[1], message)
                self.assertIs(self.replies[latest], self.old)

    def test_reviews(self):
        def comment(who, when, verdict='PASS', author=TIM, sha=HEAD):
            return dict(user=dict(login=author), created_at=str(when), body=f'{who} on {sha}: VERDICT: {verdict}')
        first, neon = comment('Astra 6.3 xhigh', 1), comment('Gemini 4 Neon', 3, author='bentelega2020')
        veto = dict(user=dict(login=TIM), state='CHANGES_REQUESTED', commit_id=HEAD, submitted_at='4')
        for fence in ['```', '~~~~']:
            example = dict(body=f"{fence}text\n{first['body']}\n{neon['body']}\n{fence}")
            self.assertTrue(g.reviews([first | example], HEAD))
            self.assertFalse(g.reviews([first, neon, comment('Astra', 4) | example], HEAD))
        for pair in [[first, neon], [comment('Codex', 2), neon], [comment('Astra', 0, 'FAIL'), first, neon],
                     [first, neon, veto | dict(state='DISMISSED')], [first, neon, veto | dict(user=dict(login='other'))]]:
            self.assertFalse(g.reviews(pair, HEAD))
        for bad in [[first, neon, veto], [first, neon, comment('Astra', 0, 'NEEDS_FIXES') | dict(updated_at='4')],
                    [first], [neon], [neon, comment('Codex', 4)], [first, comment('Neon', 1)],
                    [first, comment('Neon', 2, author='other')], [first, comment('Neon', 2, sha=SHA)],
                    [first, neon, comment('Security', 2, 'BLOCK')], [first, neon | dict(state='DISMISSED')]]:
            self.assertTrue(g.reviews(bad, HEAD), bad)

    def test_merged_pr_ci_and_fallback(self):
        pr = dict(merged_at='now', merge_commit_sha=SHA, head=dict(sha=HEAD), number=10,
                  base=dict(ref=g.LINE, repo=dict(full_name=g.REPO)))
        for prs in [[], [pr, pr], [pr | dict(merged_at=None)]]:
            self.assertRaises(a.Blocked, g.merged_pr, SHA, [BASE], prs)
        checks = [dict(id=i, head_sha=HEAD, name=n, app=dict(slug='github-actions'), status='completed', conclusion='success')
                  for i, n in enumerate(['repository-ci', 'frontend-ci', 'change-form', 'windows-installer-ci'])]
        page, empty = dict(total_count=4, check_runs=checks), dict(total_count=0, check_runs=[])
        h, statuses = g.History('.'), []
        self.enterContext(patch.object(g, 'pages', side_effect=lambda path: [page if HEAD in path else empty]))
        self.enterContext(patch.object(g, 'items', side_effect=lambda path: [pr] if path.endswith('/pulls') else statuses))
        self.enterContext(patch.object(g, 'reviews', return_value=[]))
        def verify(history=SHA, trees=b'x\nx'):
            h.git = Mock(side_effect=[history.encode(), f'{BASE} {HEAD}'.encode(), trees])
            return h.verify(BASE, SHA, SHA)
        self.assertIsNone(verify())
        self.assertRaises(a.Blocked, verify, BASE)
        self.assertRaises(a.Blocked, verify, SHA, b'x\ny')
        for change in [dict(app={}), dict(name='other'), dict(status='queued'), dict(conclusion='skipped')]:
            with patch.dict(checks[0], change):
                self.assertRaises(a.Blocked, verify)
        for state in ['pending', 'failure']:
            statuses[:] = [dict(context='other', state=state)]
            self.assertRaises(a.Blocked, verify)
        page['total_count'] += 1
        self.assertRaises(a.Blocked, g.checks, HEAD)

    def test_missing_touched_platforms(self):
        s = self.s | dict(records=['linux'], installers=dict.fromkeys(a.INSTALLERS, HEAD))
        g.decide(s, ['ship/engine.py', 'scripts/linux_ui.py'])
        for paths in [None, ['frontend/view.ts'], ['ship/mac/ui']]:
            message = self.red(g.decide, s, paths)
            self.assertRegex(message, rf"(?s)Waiting on Tim's hands-on test: {TAG}.*{a.INSTALLERS['macos']}.*{HEAD}")
            self.assertEqual(a.INSTALLERS['windows'] in message, paths != ['ship/mac/ui'])
            self.assertNotIn(a.INSTALLERS['linux'], message)

class Wiring(unittest.TestCase):
    def test_direct_dispatch_and_only_main_caller(self):
        guard = SHIP['jobs']['check']['steps'][0]
        def run(file, rid, attempt='1', event='workflow_dispatch', repo=REPO, ref='refs/heads/main', **overrides):
            env = dict(GITHUB_WORKFLOW_REF=f'{repo}/.github/workflows/{file}.yml@{ref}', RELEASE_ID=rid, GITHUB_REF=ref,
                       GITHUB_REPOSITORY=repo, GITHUB_EVENT_NAME=event, GITHUB_RUN_ATTEMPT=attempt)
            return subprocess.run(['bash', '-c', guard['run']], env=env | overrides).returncode
        for args in [('ship', ''), ('ship', '', '2', 'workflow_dispatch', 'user/fork', 'refs/tags/test'),
                     ('auto-publish', '2'), ('auto-publish', '2', '1', 'push')]:
            self.assertEqual(run(*args), 0, args)
        for args in [('ship', '2'), ('ship', '', '1', 'push'), ('auto-publish', '2', '2'), ('Auto-publish', '2'),
                     ('auto-publish', ''), ('auto-publish', '0'), ('other', '2'), ('auto-publish', '2', '1', 'push', 'user/fork')]:
            self.assertEqual(run(*args), 1, args)
        self.assertEqual(run('auto-publish', '2', GITHUB_REF='refs/heads/Main'), 1)
        self.assertEqual(guard['env'], {'RELEASE_ID': '${{ inputs.release_id }}'})

    def test_ship_gates(self):
        jobs, ship = AUTO['jobs'], SHIP['jobs']
        call, publish = jobs['ship'], ship['publish']
        self.assertEqual((call['concurrency'], call['uses']), ('ship', './.github/workflows/ship.yml'))
        self.assertIn("inputs.release_id && github.run_id || 'ship'", SHIP['concurrency'])
        self.assertTrue(all(key in jobs['find']['if'] for key in (REPO, 'refs/heads/main', 'github.run_attempt')))
        self.assertEqual(jobs['reserve']['needs'], ['find', 'gate'])
        self.assertIn("needs.reserve.outputs.ok == 'true'", call['if'])
        self.assertEqual(call['secrets'], {'TAKEOFFPAL_BETA_KEY': '${{ secrets.TAKEOFFPAL_BETA_KEY }}'})
        self.assertEqual(list(SHIP[True]['workflow_dispatch']['inputs']), ['tag'])
        for inputs in (call['with'], SHIP[True]['workflow_call']['inputs']):
            self.assertEqual(set(inputs), {'tag', 'commit', 'release_id', 'assets_digest', 'latest_id'})
        for gate in [jobs['gate'], ship['gate']]:
            self.assertEqual((gate['environment'], gate['permissions']), ('release-gate', dict(contents='read')))
            app = next(step['with'] for step in gate['steps'] if step.get('id') == 'estimator')
            self.assertEqual(app['repositories'], 'Estimator')
            self.assertEqual({v for k, v in app.items() if k.startswith('permission-')}, {'read'})
            self.assertEqual('--decide' in str(gate), gate is jobs['gate'])
        self.assertEqual(ship['gate']['needs'], 'check')
        self.assertIn('github.workflow_ref', ship['gate']['if'])
        for check in ["needs.check.result == 'success'", "needs.gate.result == 'success'",
                      "needs.gate.result == 'skipped'", "github.run_attempt == '1'"]:
            self.assertIn(check, publish['if'])
        pre, push = publish['steps'][-2:]
        self.assertTrue(pre['id'] == 'pre' and 'pre_publish' in pre['run'] and 'gate' in pre['if'])
        self.assertIn('steps.pre.outputs.snapshot', push['env']['SNAPSHOT'])
        self.assertLess(push['run'].index('git push'), push['run'].index('auto_publish.py publish'))
        self.assertIn('if [ "$GATE" = success ]', push['run'])
        self.assertIn('gh release edit "$TAG" -R "$GITHUB_REPOSITORY" --draft=false --prerelease=false --latest', push['run'])

if __name__ == '__main__':
    unittest.main()
