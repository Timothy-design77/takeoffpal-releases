"""Local-only release fixtures. Neither gh nor real releases are used."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import auto_publish as auto
import estimator_gate as gate
import release_common as common
from release_common import Blocked

BASE, HEAD, MERGE, TIP = (c * 40 for c in 'abcd')
TAG, PREV = 'v5.2.2', 'v5.2.0'
RC = 'rc-v5.2.2-1'
DIGEST = 'e' * 64
RUNS = [dict(name=name, app={'slug': 'github-actions'}, status='completed', conclusion='success')
        for name in sorted(gate.REQUIRED)]


def release(tag=TAG, draft=True, rid=3, feed=False):
    return dict(id=rid, tag_name=tag, draft=draft, prerelease=False, immutable=not draft,
                published_at=None if draft else '2026-12-10T00:00:00Z', body=f'Estimator {MERGE} (combo/v5.2.0)',
                assets=[dict(id=i, name=n, state='uploaded', size=5000, digest='sha256:' + DIGEST)
                        for i, n in enumerate(sorted(common.FILES | (common.FEED if feed else set())))])


def snapshot():
    return dict(identity=auto.identify(release(), release(PREV, False, 1)), anchor=BASE, base=BASE, unknown=False,
                records=dict.fromkeys(auto.INSTALLERS, DIGEST), attempt='1')


def green(s):
    return dict(snapshot=common.digest(s), required=list(auto.INSTALLERS), passed=True)


def pr(sha=MERGE, head=HEAD, number=1):
    return dict(number=number, labels=[], body='', merged_at='2026', merge_commit_sha=sha,
                base=dict(ref=gate.LINE, repo={'full_name': gate.REPO}), head=dict(sha=head))


def verdict(name, order, result='PASS', head=HEAD, author='Timothy-design77'):
    return dict(user=dict(login=author), created_at=f'2026-12-18T12:00:0{order}Z',
                body=f'{name} on {head}: VERDICT: {result}')


def passes():
    return [verdict('@Astra 6.3 xhigh', 1), verdict('Security Review', 2, author='bentelega2020'),
            verdict('Gemini 4 Neon', 3)]


def record():
    def step(name):
        return {'result': 'pass', 'screenshot': name + '.png'}

    platforms = {p: dict(clean_machine=True, machine='fresh VM', installer_sha256=DIGEST,
                         steps={s: step(p + s) for s in ('installer_download', 'fresh_install', 'open')})
                 for p in auto.INSTALLERS}
    steps = {s: step(s) for s in gate.FULL_STEPS}
    steps['bid_export_locked_totals']['locked_totals_match'] = True
    steps['update_from_current_release_data_preserved'].update(from_release=PREV, data_preserved=True)
    return dict(head_sha=HEAD, result='pass', public_data_only=True, plan_set='public',
                build=dict(**step('build'), installer_sha256=dict.fromkeys(platforms, DIGEST)), platforms=platforms, steps=steps)


def workflow(name):
    return yaml.safe_load((ROOT / f'workflows/{name}.yml').read_text())


class DraftTests(unittest.TestCase):
    def test_exact_newer_and_folded_floor(self):
        old = release(PREV, False)
        for tag in ['v5.2.1', PREV, 'v5.1.8', RC, 'v5.2.2-beta', 'build-12345678', 'v05.2.2',
                    'v5.2.2\n', 'v5.2', 'v5.2.2+1', 'v5.2.2.0']:
            self.assertIsNone(auto.candidate([release(tag)], old), tag)
        self.assertIsNone(auto.candidate([release()], release('v5.2.10', False)))
        self.assertIsNone(auto.candidate([release(draft=False), dict(release(), prerelease=True)], old))
        self.assertEqual(auto.candidate([release(), release('v5.2.10')], old)['tag_name'], 'v5.2.10')
        with self.assertRaises(Blocked):
            auto.candidate([release()], release(PREV))
        with self.assertRaises(Blocked):
            auto.candidate([release(), release()], old)

    def test_draft_note_is_one_full_release_line_sha(self):
        self.assertEqual(auto.source(release()['body']), MERGE)
        for notes in ['', 'Estimator abcdef00', f'Estimator {MERGE} (main)',
                      f'Estimator {HEAD}\nEstimator {MERGE}']:
            with self.assertRaises(gate.Blocked):
                auto.source(notes)

    def test_exact_files_optional_feed_and_valid_digests(self):
        for feed in (True, False):
            complete = release(feed=feed)
            common.assets(complete)
            for asset in complete['assets']:
                incomplete = copy.deepcopy(complete)
                incomplete['assets'].remove(asset)
                with self.assertRaises(Blocked, msg=asset['name']):
                    common.assets(incomplete)
        for key, value in [('state', 'new'), ('size', 0), ('digest', ''), ('name', 'extra')]:
            draft = release()
            draft['assets'][0][key] = value
            with self.assertRaises(gate.Blocked):
                auto.assets(draft)

    def test_lightweight_uses_immutable_setup_for_range_and_all_platforms_for_ship(self):
        with patch.object(auto, 'download') as download, patch.object(auto, 'manifest', return_value=BASE):
            self.assertEqual(auto.baseline(release(PREV, False), None, ROOT), BASE)
            download.assert_called_once()
            self.assertEqual(auto.required_platforms(['docs/test'], True), list(auto.INSTALLERS))
            self.assertEqual(auto.baseline({}, 'Estimator ' + HEAD, ROOT), HEAD)
            download.assert_called_once()

    def test_sidecar_and_optional_feed_match_ship(self):
        draft = release(feed=True)
        meta = common.assets(draft)
        note = dict(windows=dict(url=f'https://github.com/{common.RELEASES}/releases/download/{TAG}/TakeoffPal-Setup.exe',
                                 sha256=DIGEST))
        with patch.object(auto, 'download') as download:
            download.return_value.read_bytes.return_value = b'wrong'
            with self.assertRaisesRegex(Blocked, 'sidecar'):
                auto.check_files(draft, meta, ROOT)
            for change in ({}, {'sha256': '1' * 64}, {'url': 'wrong'}):
                feed = dict(windows={**note['windows'], **change})
                download.return_value.read_bytes.side_effect = [DIGEST.encode()] * 3 + [json.dumps(feed).encode()]
                if change:
                    with self.assertRaises(Blocked):
                        auto.check_files(draft, meta, ROOT)
                else:
                    auto.check_files(draft, meta, ROOT)
            download.return_value.read_bytes.side_effect = [DIGEST.encode()] * 3 + [json.dumps(dict(note, mac={})).encode()]
            with self.assertRaisesRegex(Blocked, 'Mac signing'):
                auto.check_files(draft, meta, ROOT)


class PrivateTests(unittest.TestCase):
    def test_range_must_be_forward_on_first_parent(self):
        history = gate.History('.')
        history.git = Mock(return_value='\n'.join([TIP, MERGE, BASE]).encode())
        self.assertEqual(history.release_range(BASE, MERGE, TIP), [MERGE])
        self.assertEqual(history.release_range(MERGE, TIP, TIP), [TIP])
        for start, end in [(BASE, HEAD), (HEAD, MERGE), (TIP, MERGE), (BASE, BASE)]:
            with self.assertRaises(Blocked):
                history.release_range(start, end, TIP)

    def test_merged_pr_identity(self):
        self.assertEqual(gate.merged_pr(MERGE, [BASE, HEAD], [pr()]), (1, HEAD))
        for pulls in [[], [pr(head=BASE)], [pr(sha=HEAD)], [dict(pr(), merged_at=None)], [pr(), pr()]]:
            with self.assertRaises(gate.Blocked):
                gate.merged_pr(MERGE, [BASE, HEAD], pulls)

    @patch.object(gate, 'items', return_value=[])
    def test_required_ci_and_fallback(self, items):
        def problems(runs, fallback=None):
            responses = [runs] if fallback is None else [runs, fallback]
            with patch.object(gate, 'checks', side_effect=responses) as checks:
                errors = gate.ci_problems(MERGE, HEAD)
                self.assertEqual(checks.call_args.args[0], HEAD if fallback is not None else MERGE)
                return errors

        self.assertFalse(problems(RUNS))
        self.assertFalse(problems([], RUNS))
        self.assertTrue(problems([], []))
        self.assertTrue(problems([dict(RUNS[0], name='other')]))
        for name in gate.REQUIRED:
            self.assertTrue(problems([r for r in RUNS if r['name'] != name]))
        for change in [dict(app={'slug': 'another-app'}), dict(conclusion='failure'), dict(status='queued'),
                       dict(conclusion='neutral'), dict(conclusion='skipped')]:
            runs = copy.deepcopy(RUNS)
            next(r for r in runs if r['name'] == 'windows-installer-ci').update(change)
            self.assertTrue(problems(runs))
            self.assertTrue(problems([], runs))
        extra = dict(RUNS[0], name='extra', conclusion='cancelled')
        self.assertTrue(problems([*RUNS, extra]))
        self.assertFalse(problems([*RUNS, dict(extra, conclusion='skipped')]))

    def test_latest_status_per_context_including_merge_on_fallback(self):
        green = dict(context='lint', state='success')
        for state in ('pending', 'failure', 'error'):
            bad = dict(green, state=state)
            for merge, head, blocked in [([bad], [], True), ([], [bad, green], True),
                                         ([], [green, bad], False), ([green, dict(bad, context='other')], [], True)]:
                with patch.object(gate, 'checks', side_effect=[[], RUNS]), patch.object(
                        gate, 'items', side_effect=[merge, head]) as items:
                    self.assertEqual(bool(gate.ci_problems(MERGE, HEAD)), blocked)
                    self.assertEqual([c.args[0] for c in items.call_args_list],
                                     [f'commits/{sha}/statuses' for sha in (MERGE, HEAD)])
        steps = workflow('auto-publish')['jobs']['verify']['steps']
        token = next(step for step in steps if step.get('id') == 'estimator')
        self.assertEqual(token['with']['permission-statuses'], 'read')

    def test_partial_response_is_not_absence(self):
        with patch.object(gate, 'pages', return_value=[dict(total_count=1, check_runs=[])]):
            with self.assertRaises(gate.Blocked):
                gate.checks(MERGE)

    def test_trusted_latest_full_sha_and_neon_last(self):
        def tier_reviews(events, head):
            return gate.reviews(events, head, ['astra', 'security', 'neon'])

        self.assertFalse(tier_reviews(list(reversed(passes())), HEAD))
        for i in range(3):
            events = passes()
            events.pop(i)
            self.assertTrue(tier_reviews(events, HEAD))
        for change in [verdict('security-review', 4, 'FAIL'), verdict('astra', 4, 'NEEDS_FIXES'),
                       verdict('neon', 4, 'CHANGES'), verdict('astra', 4), verdict('codex', 4)]:
            self.assertTrue(tier_reviews(passes() + [change], HEAD))
        for neon in [verdict('neon', 3, head=BASE), verdict('neon', 3, head=HEAD[:8]),
                     verdict('neon', 3, author='outsider'), dict(verdict('neon', 3), state='DISMISSED'),
                     verdict('neon', 2)]:
            self.assertTrue(tier_reviews(passes()[:2] + [neon], HEAD))

    def test_full_proof(self):
        def screenshot(name, compression=0):
            data = io.BytesIO()
            pixels = hashlib.shake_256(name.encode()).digest(64 * 64)
            Image.frombytes('L', (64, 64), pixels).save(data, 'PNG', compress_level=compression)
            return data.getvalue()

        def valid(rec, read=screenshot):
            return gate.valid_proof(rec, HEAD, lambda tested: tested == BASE, read, 'full')

        self.assertTrue(valid(record()))
        self.assertTrue(valid(dict(record(), head_sha=BASE)))
        for raw in [b'fake', b'\xff\xd8\xff' + bytes(1024), screenshot('build')[:-100]]:
            self.assertFalse(valid(record(), lambda name: raw if name == 'build.png' else screenshot(name)))
        for compression in (0, 6):
            self.assertFalse(valid(record(), lambda name: screenshot('build.png', compression)
                                   if name == 'save_reopen.png' else screenshot(name)))
        rec = record()
        rec['build']['installer_sha256']['linux'] = '1' * 64
        self.assertFalse(valid(rec))
        rec['platforms']['linux']['installer_sha256'] = '1' * 64
        self.assertTrue(valid(rec))
        for field in record():
            rec = record()
            del rec[field]
            self.assertFalse(valid(rec), field)
        for field, value in [('head_sha', TIP), ('result', 'fail'), ('public_data_only', False)]:
            self.assertFalse(valid(dict(record(), **{field: value})))
        for platform in auto.INSTALLERS:
            for field in ('machine', 'clean_machine', 'steps', 'installer_sha256'):
                rec = record()
                del rec['platforms'][platform][field]
                self.assertFalse(valid(rec))
        for step in gate.FULL_STEPS:
            rec = record()
            rec['steps'][step]['screenshot'] = '../other.png'
            self.assertFalse(valid(rec))
        rec = record()
        rec['steps']['bid_export_locked_totals']['locked_totals_match'] = False
        self.assertFalse(valid(rec))

    def test_current_reviews_trusted_and_exact(self):
        for first in ('astra', '@codex'):
            pair = [verdict(first, 1), verdict('Neon', 2)]
            self.assertFalse(gate.reviews(pair, HEAD))
            for bad in (pair[:1], pair[1:], [verdict(first, 3), pair[1]], pair + [verdict(first, 3, 'FAIL')],
                        [dict(pair[0], user={'login': 'guest'}), pair[1]], [pair[0], verdict('neon', 3, head=TIP)]):
                self.assertTrue(gate.reviews(bad, HEAD))

    def test_range_includes_earlier_pr_without_retroactive_tier_records(self):
        history = gate.History('.')
        history.policy = Mock(side_effect=lambda sha: {'version': 1} if sha == TIP else None)
        history.git = Mock(return_value=f'{BASE} {HEAD}'.encode())
        history.release_range = Mock(return_value=[MERGE, TIP])
        history.changes = Mock(return_value=[])
        history.proof = Mock()
        second = passes()
        def items(path):
            return {f'commits/{MERGE}/pulls': [pr()], f'commits/{TIP}/pulls': [pr(TIP, HEAD, 2)],
                    'issues/1/comments': passes(), 'issues/2/comments': second}.get(path, [])
        with patch.object(gate, 'items', side_effect=items), patch.object(gate, 'checks', return_value=RUNS):
            history.verify(BASE, MERGE, TIP)
            second.pop()
            with self.assertRaisesRegex(Blocked, 'PR 2'):
                history.verify(BASE, MERGE, TIP)
            history.proof.assert_not_called()

    def test_own_tier_controls_pr_head_ci_reviews_and_record(self):
        lighter = sorted(gate.REQUIRED - {'windows-installer-ci'})
        policy = dict(paths=dict(green=['docs/**'], red=['ship/**']), added_only_green=[], default_tier='yellow',
                      tim_yes=dict(paths=['ship/legal'], deleted_paths=[], bases=[]),
                      gates=dict(green=dict(ci=lighter, reviews=['codex'], e2e='none'),
                                 yellow=dict(ci=lighter, reviews=['astra', 'neon'], e2e='light'),
                                 red=dict(ci=sorted(gate.REQUIRED), reviews=['astra', 'security', 'neon'], e2e='full')))
        history = gate.History('.')
        history.git = Mock(side_effect=lambda *args: BASE.encode() if args[0] == 'merge-base' else f'{BASE} {HEAD}'.encode())
        history.policy = Mock(return_value=policy)
        history.proof = Mock(return_value=True)
        events = [verdict('Codex', 1)]
        def items(path):
            return {f'commits/{MERGE}/pulls': [pr()], 'issues/1/comments': events}.get(path, [])
        with patch.object(gate, 'items', side_effect=items), patch.object(gate, 'checks', return_value=RUNS[:-1]) as ci:
            history.changes = Mock(return_value=[('M', 'docs/guide.md')])
            history.check_pr(MERGE, False, True)
            history.proof.assert_not_called()
            with self.assertRaisesRegex(Blocked, 'windows-installer'):
                history.check_pr(MERGE, True, True)
            history.changes.return_value = [('M', 'frontend/feature')]
            with self.assertRaisesRegex(Blocked, 'astra'):
                history.check_pr(MERGE, False, True)
            events[:] = [verdict('Astra', 1), verdict('Neon', 2)]
            history.check_pr(MERGE, False, True)
            history.proof.assert_called_with(1, HEAD, 'light')
            history.proof.return_value = False
            with self.assertRaisesRegex(Blocked, 'yellow'):
                history.check_pr(MERGE, False, True)
            history.changes.return_value = [('M', 'ship/test')]
            with self.assertRaisesRegex(Blocked, 'windows-installer'):
                history.check_pr(MERGE, False, True)
            ci.return_value = RUNS
            with self.assertRaisesRegex(Blocked, 'security'):
                history.check_pr(MERGE, False, True)
            events[:] = passes()
            with self.assertRaisesRegex(Blocked, 'red'):
                history.check_pr(MERGE, False, True)
            history.proof.return_value = True
            history.check_pr(MERGE, True, True)
            history.proof.assert_called_with(1, HEAD, 'full')
            history.changes.return_value = [('M', 'ship/legal')]
            with self.assertRaisesRegex(Blocked, 'approval'):
                history.check_pr(MERGE, True, True)
            events.append(dict(verdict('Tim', 4), body='Tim approved ' + HEAD))
            history.check_pr(MERGE, True, True)

    def test_unreadable_policy_is_not_absence(self):
        history = gate.History('.')
        history.git = Mock(side_effect=[b'', b'exists', b'{}'])
        self.assertIsNone(history.policy(HEAD))
        with self.assertRaises(Blocked):
            history.policy(TIP)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.snap = snapshot()
        self.draft = release()
        self.latest = release(PREV, False, 1)
        self.receipts = {}
        def mock(name, **kw):
            obj = patch.object(auto, name, **kw)
            self.addCleanup(obj.stop)
            return obj.start()
        self.manual = mock('manual_key', return_value='ship/manual/observed')
        self.dispatch = mock('run')
        self.issue = mock('issue')
        self.summary = mock('summary')
        self.runs = []
        mock('api', side_effect=lambda path: {'releases/latest': self.latest,
             'actions/workflows/ship.yml/runs?branch=main&per_page=100': {'workflow_runs': self.runs},
             'git/ref/heads/main': {'object': {'sha': TIP}}}[path])
        mock('all_items', side_effect=lambda *_: [self.draft])
        mock('markers', side_effect=lambda anchor, key: self.receipts.get((anchor, key)))
        mock('mark', side_effect=lambda anchor, key, desc: self.receipts.update({(anchor, key): desc}))
        self.out = mock('output')
        env = patch.dict(os.environ, GITHUB_RUN_ATTEMPT='1', GITHUB_SHA=TIP)
        env.start()
        self.addCleanup(env.stop)

    def poll(self, proof=None):
        self.out.reset_mock()
        with patch.dict(os.environ, SNAPSHOT=json.dumps(self.snap),
                        GATE=json.dumps(green(self.snap) if proof is None else proof)):
            auto.reserve()
            if self.out.called:
                self.out.assert_called_once_with('ready', True)
                auto.dispatch()

    def test_inventory_through_dispatch_with_private_gate_and_no_frontend_change(self):
        # Exercise the real handoff using a single merged PR with CI on its head.
        with patch.object(auto, 'annotation', return_value=(BASE, 'Estimator ' + BASE)), \
                patch.object(auto, 'check_files'), patch.object(auto, 'download'), \
                patch.object(auto, 'manifest', side_effect=[HEAD, MERGE]):
            with self.assertRaisesRegex(Blocked, 'manifest'):
                auto.inventory()
            self.out.assert_not_called()
            auto.inventory()
        self.snap = self.out.call_args.args[1]
        self.out.reset_mock()
        history = gate.History('.')
        history.pin = history.current_tip = Mock(return_value=TIP)
        history.changes = Mock(return_value=[('M', 'docs/guide.md')])
        history.git = Mock(side_effect=lambda *args: {'rev-list': f'{TIP}\n{MERGE}\n{BASE}',
                           'ls-tree': '', 'show': f'{BASE} {HEAD}'}[args[0]].encode())
        events = [verdict('Codex', 1), verdict('Neon', 2)]
        def items(path):
            return {f'commits/{MERGE}/pulls': [pr()], 'issues/1/comments': events}.get(path, [])
        with patch.dict(os.environ, SNAPSHOT=json.dumps(self.snap), RUNNER_TEMP='/tmp'), \
                patch.object(auto, 'History', return_value=history), patch.object(gate, 'items', side_effect=items), \
                patch.object(gate, 'checks', side_effect=[[], [], [], RUNS, [], RUNS]):
            with self.assertRaisesRegex(Blocked, 'CI missing'):
                auto.private()
            neon = events.pop()
            with self.assertRaisesRegex(Blocked, 'neon'):
                auto.private()
            self.out.assert_not_called()
            self.issue.assert_not_called()
            self.dispatch.assert_not_called()
            events.append(neon)
            auto.private()
        proof = self.out.call_args.args[1]
        self.assertEqual(proof['required'], [])
        self.poll(proof)
        self.dispatch.assert_called_once()

    def test_only_tag_sent_and_failed_attempt_not_repeated_on_schedule(self):
        self.poll()
        self.dispatch.assert_called_once_with('gh', 'workflow', 'run', 'ship.yml', '-R', common.RELEASES,
                                               '--ref', 'main', '-f', 'tag=' + TAG)
        self.poll()
        self.poll()
        self.assertEqual(self.dispatch.call_count, 1)
        self.snap['records']['linux'] = 'f' * 64
        self.poll()
        self.assertEqual(self.dispatch.call_count, 2)
        self.draft['assets'][0]['digest'] = 'sha256:' + 'a' * 64
        self.snap['identity'] = auto.identify(self.draft, self.latest)
        self.poll()
        self.assertEqual(self.dispatch.call_count, 3)

    def test_no_issue_or_dispatch_for_automated_failure_or_stale_snapshot(self):
        self.snap['records'] = {}
        good = green(self.snap)
        for bad in (dict(good, passed=False), dict(good, snapshot='wrong'), dict(good, required=['unknown'])):
            with self.assertRaises(Blocked):
                self.poll(bad)
        for key, value in [('tag_name', 'v5.2.1'), ('draft', False), ('body', ''), ('assets', []), ('id', 5)]:
            self.draft = dict(release(), **{key: value})
            with self.assertRaises(Blocked):
                self.poll()
        self.issue.assert_not_called()
        self.dispatch.assert_not_called()

    def test_active_ship_and_confirmed_test_failure_never_prompt_or_dispatch(self):
        self.runs.append(dict(status='in_progress'))
        self.poll()
        self.runs.clear()
        self.snap['records']['linux'] = False
        with self.assertRaisesRegex(Blocked, 'fresh-install test failed'):
            self.poll()
        self.issue.assert_not_called()
        self.dispatch.assert_not_called()

    def test_failed_manual_ship_blocks_the_next_automatic_attempt(self):
        event = dict(path='.github/workflows/ship.yml', head_branch='main', head_sha=TIP,
                     head_repository=dict(full_name=common.RELEASES), event='workflow_dispatch',
                     id=8, run_attempt=2, run_started_at='2026-12-18T00:15:00Z')
        for a in self.draft['assets']:
            a['updated_at'] = '2026-12-18T00:00:00Z'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'event.json'
            path.write_text(json.dumps(dict(workflow_run=event)))
            rows = dict(jobs=[dict(name='check (ubuntu-latest, app)', id=6)])
            with patch.dict(os.environ, GITHUB_EVENT_PATH=str(path)), patch.object(auto, 'annotation', return_value=(BASE, None)), \
                    patch.object(auto, 'api', side_effect=[rows, self.latest]), \
                    patch.object(auto, 'run', return_value=b'2026-12-18T00:15:04.123Z    TAG: v5.2.2\r\n'):
                auto.failed_manual()
        self.poll()
        self.dispatch.assert_not_called()
        self.manual.return_value = 'ship/manual/changed'
        self.poll()
        self.dispatch.assert_called_once()

    def test_lost_response_and_partial_rerun_do_not_dispatch_again(self):
        self.dispatch.side_effect = Blocked('Lost response')
        with self.assertRaises(Blocked):
            self.poll()
        self.poll()
        self.dispatch.assert_called_once()
        with patch.dict(os.environ, SNAPSHOT=json.dumps(self.snap), GITHUB_RUN_ATTEMPT='2'):
            with self.assertRaises(Blocked):
                auto.dispatch()

    def test_each_required_platform_missing_then_restored(self):
        title = "Waiting on Tim's hands-on test: " + TAG
        for p, name in auto.INSTALLERS.items():
            self.snap = snapshot()
            self.snap['records'].pop(p)
            self.poll()
            self.dispatch.assert_not_called()
            self.assertEqual(self.issue.call_args.args[0], title)
            for item in (name, p, DIGEST):
                self.assertIn(item, self.issue.call_args.args[1])
        self.snap = snapshot()
        self.poll()
        self.issue.assert_called_with(title, '')
        self.dispatch.assert_called_once()

    def test_live_checker_and_missing_or_stale_screenshot(self):
        self.assertEqual(auto.required_platforms(['ship/windows/test'], False), ['windows'])
        self.assertEqual(auto.required_platforms(['ship/mac/test'], False), ['macos'])
        self.assertCountEqual(auto.required_platforms(['ship/unix/test'], False), ['linux', 'macos'])
        self.assertCountEqual(auto.required_platforms(['frontend/view'], False), auto.INSTALLERS)
        self.assertFalse(auto.required_platforms(['docs/test'], False))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / TAG
            folder.mkdir()
            installer = root / 'app'
            installer.write_bytes(b'setup')
            steps = {}
            for name in auto.checker.STEPS:
                shot = folder / (name + '.png')
                Image.new('RGB', (10, 10)).save(shot)
                steps[name] = dict(result='pass', screenshot=shot.name)
            rec = dict(machine='fresh', tester='test', date='2026-12-18', result='pass', steps=steps,
                       fresh_install=True, used_workarounds=False, installer_sha256=common.file_digest(installer))
            (folder / 'macos.json').write_text(json.dumps(rec))
            self.assertTrue(auto.record(TAG, 'macos', installer, root))
            self.assertFalse(auto.record(TAG, 'linux', installer, root))
            installer.write_bytes(b'changed')
            self.assertFalse(auto.record(TAG, 'macos', installer, root))
            installer.write_bytes(b'setup')
            shot.unlink()
            self.assertIsNone(auto.record(TAG, 'macos', installer, root))
            (folder / 'macos.json').write_text(json.dumps(dict(rec, result='fail')))
            self.assertIs(auto.record(TAG, 'macos', installer, root), False)

    def test_upsert_one_bot_issue_and_close(self):
        bot = dict(number=2, user=dict(login=common.BOT), title=TAG, state='open', body='old')
        matches = [dict(bot, user=dict(login='guest')), dict(bot, pull_request={})]
        with patch.object(common, 'all_items', return_value=matches), patch.object(common, 'api') as api:
            common.issue(TAG, 'new')
            api.assert_called_with('issues', '-f', 'title=' + TAG, '-f', 'body=new')
            matches.append(bot)
            common.issue(TAG, 'new')
            api.assert_called_with('issues/2', '-X', 'PATCH', '-f', 'state=open', '-f', 'body=new')
            common.issue(TAG, '')
            api.assert_called_with('issues/2', '-X', 'PATCH', '-f', 'state=closed')

    def test_ship_bytes_match_live_main_and_no_new_publish_path(self):
        ship = ROOT / 'workflows/ship.yml'
        ref = subprocess.run(['git', 'show', 'main:.github/workflows/ship.yml'], cwd=ROOT, capture_output=True)
        if ref.returncode == 0:
            self.assertEqual(ship.read_bytes(), ref.stdout)
        blob = b'blob %d\0' % ship.stat().st_size + ship.read_bytes()
        self.assertEqual(hashlib.sha1(blob).hexdigest(), 'ab356b62a521fc28d475ca22b839b892363d9343')
        jobs = workflow('auto-publish')['jobs']
        self.assertEqual(jobs['dispatch']['if'], "needs.reserve.outputs.ready == 'true'")
        self.assertEqual(jobs['reserve']['needs'], ['inventory', 'verify'])
        self.assertEqual(jobs['reserve']['permissions']['actions'], 'read')
        self.assertNotIn('actions', jobs['inventory']['permissions'])
        self.assertNotIn('permissions', jobs['verify'])
        self.assertNotIn('make_latest', (ROOT / 'auto_publish.py').read_text())
