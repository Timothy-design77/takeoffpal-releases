"""Local-only release fixtures. Neither gh nor real releases are used."""
import copy
import hashlib
import json
import os
import re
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
import automatic_ship as ship
import recovery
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
    return dict(identity=auto.identify(release(), release(PREV, False, 1)), anchor=BASE, base=BASE, key="ship/attempt/test",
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


def workflow(name):
    return yaml.safe_load((ROOT / f'workflows/{name}.yml').read_text())


class DraftTests(unittest.TestCase):
    def test_exact_newer_and_folded_floor(self):
        old = release(PREV, False)
        self.assertEqual(auto.candidate([release(None), release()], old)['tag_name'], TAG)
        self.assertFalse(common.production(release(None, False)))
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
            with self.assertRaises(Blocked):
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
            with self.assertRaises(Blocked):
                auto.assets(draft)

    def test_sidecar_and_optional_feed_match_ship(self):
        draft = release(feed=True)
        meta = common.assets(draft)
        note = dict(windows=dict(url=f'https://github.com/{common.RELEASES}/releases/download/{TAG}/TakeoffPal-Setup.exe',
                                 sha256=DIGEST))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in auto.INSTALLERS.values():
                (root / (name + '.sha256')).write_text(DIGEST)
            for change in ({}, {'sha256': '1' * 64}, {'url': 'wrong'}):
                (root / 'latest.json').write_text(json.dumps(dict(windows={**note['windows'], **change})))
                if change:
                    with self.assertRaises(Blocked):
                        auto.check_files(TAG, meta, root)
                else:
                    auto.check_files(TAG, meta, root)
            (root / 'latest.json').write_text(json.dumps(dict(note, mac={})))
            with self.assertRaisesRegex(Blocked, 'Mac signing'):
                auto.check_files(TAG, meta, root)
            (root / (name + '.sha256')).write_text('wrong')
            with self.assertRaisesRegex(Blocked, 'sidecar'):
                auto.check_files(TAG, meta, root)


class PrivateTests(unittest.TestCase):
    def test_only_release_pr_even_with_historical_direct_commits(self):
        history = gate.History('.')
        history.git = Mock(side_effect=lambda *args: {
            'rev-list': f'{TIP}\n{MERGE}\n{HEAD}\n{BASE}', 'show': f'{TIP} {HEAD}',
            'rev-parse': f'{TIP}\n{TIP}', 'diff': 'frontend/view\0'}[args[0]].encode())
        def items(path):
            return {f'commits/{MERGE}/pulls': [pr()], 'issues/1/comments': passes(), 'pulls/1/reviews': []}[path]
        with patch.object(gate, 'items', side_effect=items), patch.object(gate, 'ci_problems', return_value=[]):
            self.assertEqual(history.verify(BASE, MERGE, TIP), ['frontend/view'])
            self.assertIsNone(history.verify(None, MERGE, TIP))
            self.assertIsNone(history.verify('e' * 40, MERGE, TIP))
            for start, end in [(BASE, 'e' * 40), (TIP, MERGE), (MERGE, MERGE)]:
                with self.assertRaises(Blocked):
                    history.verify(start, end, TIP)

    def test_squash_fetches_exact_pr_head_and_checks_tree(self):
        history = gate.History('.')
        history.fetch = Mock(return_value=HEAD)
        with patch.object(gate, 'items', return_value=[pr()]), patch.object(gate, 'checks', side_effect=[[], RUNS]):
            history.git = Mock(side_effect=[MERGE.encode(), BASE.encode(), f'{BASE}\n{TIP}'.encode()])
            with self.assertRaisesRegex(Blocked, 'tree'):
                history.verify(None, MERGE, MERGE)
            history.fetch.assert_called_once_with('refs/pull/1/head')

    def test_merged_pr_identity(self):
        self.assertEqual(gate.merged_pr(MERGE, [BASE, HEAD], [pr()]), (1, HEAD))
        for pulls in [[], [pr(head=BASE)], [pr(sha=HEAD)], [dict(pr(), merged_at=None)], [pr(), pr()]]:
            with self.assertRaises(Blocked):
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
        vercel = dict(RUNS[0], name='Vercel Preview', app={'slug': 'vercel'})
        self.assertFalse(problems([vercel], RUNS))
        self.assertTrue(problems([vercel], RUNS[:-1]))
        self.assertTrue(problems([vercel], [*RUNS[:-1], dict(RUNS[-1], conclusion='failure')]))
        self.assertTrue(problems([dict(vercel, conclusion='failure')], RUNS))
        self.assertTrue(problems([vercel, RUNS[0]]))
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
            with self.assertRaises(Blocked):
                gate.checks(MERGE)

    def test_trusted_latest_full_sha_and_neon_last(self):
        self.assertFalse(gate.reviews(list(reversed(passes())), HEAD))
        for who in ('security-review', 'Astra', 'Neon', 'Codex', 'Accessibility QA', 'Reviewer (independent)'):
            for result in ('CHANGES', 'NEEDS_FIXES', 'FAIL'):
                self.assertTrue(gate.reviews(passes() + [verdict(who, 4, result)], HEAD))
        pair = [verdict('Codex', 1), verdict('Neon', 2)]
        self.assertTrue(gate.reviews(pair + [verdict('Astra', 3, 'NEEDS_FIXES')], HEAD))
        blocked = [verdict('Astra', 1), verdict('Security Review', 2, 'FAIL'), verdict('Neon', 3)]
        self.assertTrue(gate.reviews(blocked, HEAD))
        cleared = blocked + [verdict('Security Review', 4)]
        self.assertTrue(gate.reviews(cleared, HEAD))
        self.assertFalse(gate.reviews(cleared + [verdict('Neon', 5)], HEAD))
        self.assertFalse(gate.reviews(pair + [verdict('Astra', 3, 'FAIL', author='outsider')], HEAD))
        self.assertFalse(gate.reviews(pair + [verdict('Astra', 3, 'FAIL', head=TIP)], HEAD))
        for neon in [verdict('neon', 3, head=BASE), verdict('neon', 3, head=HEAD[:8]),
                     verdict('neon', 3, author='outsider'), dict(verdict('neon', 3), state='DISMISSED'),
                     verdict('neon', 2)]:
            self.assertTrue(gate.reviews(passes()[:2] + [neon], HEAD))

    def test_current_reviews_trusted_and_exact(self):
        for first in ('astra', '@codex'):
            pair = [verdict(first, 1), verdict('Neon', 2)]
            self.assertFalse(gate.reviews(pair, HEAD))
            for bad in (pair[:1], pair[1:], [verdict(first, 3), pair[1]], pair + [verdict(first, 3, 'FAIL')],
                        [dict(pair[0], user={'login': 'guest'}), pair[1]], [pair[0], verdict('neon', 3, head=TIP)]):
                self.assertTrue(gate.reviews(bad, HEAD))


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.snap, self.draft, self.latest = snapshot(), release(), release(PREV, False, 1)
        self.receipts, self.calls, self.runs = [], [], []
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, GITHUB_RUN_ATTEMPT='1', GITHUB_SHA=TIP, GITHUB_RUN_ID='23',
                                    RUNNER_TEMP=str(self.tmp), GITHUB_REPOSITORY=common.RELEASES,
                                    GITHUB_REF='refs/heads/main', GITHUB_STEP_SUMMARY=str(self.tmp / 'summary')))
        def mock(name, **kw):
            return self.enterContext(patch.object(auto, name, **kw))
        def api(path, *args):
            if path.endswith('/dispatches'):
                self.calls.append(args)
                return {'workflow_run_id': 33}
            return {'releases/latest': self.latest, 'git/ref/heads/main': {'object': {'sha': TIP}},
                    'actions/workflows/ship.yml/runs?branch=main&per_page=100': {'workflow_runs': self.runs}}[path]
        mock('api', side_effect=api)
        mock('all_items', side_effect=lambda *_: [self.draft])
        mock('markers', return_value=self.receipts)
        mock('mark', side_effect=lambda _, key, desc: self.receipts.append(dict(context=key, description=desc)))
        mock('annotation', return_value=(BASE, 'Estimator ' + BASE))
        mock('evidence_tree', return_value=HEAD)
        self.ready = mock('ready')
        self.out = mock('output')

    def poll(self, proof=None):
        with patch.dict(os.environ, SNAPSHOT=json.dumps(self.snap),
                        GATE=json.dumps(green(self.snap) if proof is None else proof)):
            auto.dispatch()

    def test_inventory_to_dispatch_and_early_duplicate_skip(self):
        with patch.object(auto, 'download') as download, patch.object(auto, 'check_files'), \
                patch.object(auto, 'manifest', side_effect=[HEAD, MERGE]):
            auto.inventory()
            draft = self.out.call_args.args[1]
            with patch.dict(os.environ, DRAFT=json.dumps(draft)):
                with self.assertRaisesRegex(Blocked, 'manifest'):
                    auto.inspect_files()
                auto.inspect_files()
            self.snap = self.out.call_args.args[1]
            history = Mock()
            history.pin.return_value = history.current_tip.return_value = TIP
            history.verify.return_value = ['docs/test']
            with patch.dict(os.environ, SNAPSHOT=json.dumps(self.snap)), patch.object(auto, 'History', return_value=history):
                auto.private()
            history.verify.assert_called_once_with(BASE, MERGE, TIP)
            proof = self.out.call_args.args[1]
            self.assertEqual(proof['required'], [])
            self.poll(proof)
            self.assertEqual(len(self.calls), 1)
            download.reset_mock()
            auto.inventory()
            download.assert_not_called()

    def test_dispatch_is_bound_and_only_once_per_evidence_tree_and_draft(self):
        self.poll()
        self.poll()
        self.assertEqual(len(self.calls), 1)
        self.assertIn('inputs[tag]=' + TAG, self.calls[0])
        self.assertIn('inputs[approval]=23/1/' + common.digest([TIP, self.snap['identity']]), self.calls[0])
        self.out.assert_called_once_with('ship', 33)
        self.assertEqual([r['description'] for r in self.receipts], ['reserved 23', 'dispatched 33'])
        self.snap['key'] += 'changed'
        self.poll()
        self.assertEqual(len(self.calls), 2)

    def test_failed_or_abandoned_reservation_retries(self):
        self.receipts.append(dict(context=self.snap['key'], description='reserved 19'))
        recheck = auto.recheck
        def move_after_reservation(snap):
            if self.receipts[-1]['description'] == 'reserved 23':
                with patch.dict(os.environ, GITHUB_SHA=BASE):
                    return recheck(snap)
            return recheck(snap)
        with patch.object(auto, 'recheck', side_effect=move_after_reservation), self.assertRaisesRegex(Blocked, 'branch changed'):
            self.poll()
        self.assertEqual(self.receipts[-1]['description'], 'failed 23')
        self.ready.side_effect = Blocked('recovery unavailable')
        with self.assertRaisesRegex(Blocked, 'recovery'):
            self.poll()
        self.ready.side_effect = None
        self.poll()
        self.assertEqual(len(self.calls), 1)

    def test_lost_response_does_not_authorize_a_run(self):
        api = auto.api
        def lost_response(path, *args):
            if path.endswith('/dispatches'):
                raise Blocked('lost response')
            return api(path, *args)
        with patch.object(auto, 'api', side_effect=lost_response), self.assertRaises(Blocked):
            self.poll()
        self.out.assert_not_called()
        self.assertEqual(self.receipts[-1]['description'], 'failed 23')
        self.poll()
        self.out.assert_called_once_with('ship', 33)

    def test_stale_snapshot_incomplete_gate_and_red_test_block(self):
        for change in (dict(passed=False), dict(snapshot='wrong'), dict(required=['unknown'])):
            with self.assertRaises(Blocked):
                self.poll({**green(self.snap), **change})
        for key, value in [('tag_name', 'v5.2.1'), ('draft', False), ('body', ''), ('assets', []), ('id', 5)]:
            self.draft = dict(release(), **{key: value})
            with self.assertRaises(Blocked):
                self.poll()
        self.draft = release()
        self.snap['records']['linux'] = False
        with self.assertRaisesRegex(Blocked, 'fresh-install test failed'):
            self.poll()
        self.assertFalse(self.calls)

    def test_active_ship_and_failed_manual_block_even_when_one_log_missing(self):
        self.runs.append(dict(status='in_progress'))
        with self.assertRaisesRegex(Blocked, 'active'):
            self.poll()
        for asset in self.draft['assets']:
            asset['updated_at'] = '2026-12-01'
        for result in ('failure', 'timed_out', 'startup_failure'):
            self.runs[:] = [dict(status='completed', actor={'login': 'Timothy-design77'}, conclusion=result,
                                 run_started_at='2026-12-10', head_sha=BASE, id=8, run_attempt=2)]
            with patch.object(auto, 'jobs', return_value=[dict(name='check (app)', id=i) for i in (6, 7)]), \
                    patch.object(auto, 'run', side_effect=[Blocked('missing'), b'2026-12-10T00:15:04Z    TAG: v5.2.2\r\n']), \
                    self.assertRaisesRegex(Blocked, 'Manual Ship failed'):
                self.poll()
        self.assertFalse(self.calls)

    def test_missing_records_fail_run_with_exact_notice_and_hashes(self):
        self.snap['records'] = {}
        with patch.dict(os.environ, SNAPSHOT=json.dumps(self.snap), GATE=json.dumps(green(self.snap))), \
                patch.object(sys, 'argv', ['script', 'dispatch']), patch('sys.stdout'):
            self.assertEqual(common.main({'dispatch': auto.dispatch}), 1)
        summary = (self.tmp / 'summary').read_text()
        for item in ["Waiting on Tim's hands-on test: " + TAG, *auto.INSTALLERS, *auto.INSTALLERS.values(), DIGEST]:
            self.assertIn(item, summary)
        self.assertFalse(self.calls)


class EvidenceTests(unittest.TestCase):
    def test_live_checker_and_unknown_front_end(self):
        self.assertEqual(auto.required_platforms(['ship/windows/test'], False), ['windows'])
        self.assertEqual(auto.required_platforms(['ship/mac/test'], False), ['macos'])
        self.assertCountEqual(auto.required_platforms(['ship/unix/test'], False), ['linux', 'macos'])
        self.assertCountEqual(auto.required_platforms(['frontend/view'], False), auto.INSTALLERS)
        self.assertCountEqual(auto.required_platforms([], True), auto.INSTALLERS)
        self.assertFalse(auto.required_platforms(['docs/test'], False))

    def test_decode_each_step_and_compare_pixels(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / TAG
        folder.mkdir()
        installer = root / 'app'
        installer.write_bytes(b'setup')
        steps = {}
        for i, name in enumerate(auto.checker.STEPS):
            shot = folder / (name + '.png')
            image = Image.new('RGB', (100, 100))
            image.putpixel((i, 0), (255, 255, 255))
            image.save(shot)
            steps[name] = dict(result='pass', screenshot=shot.name)
        rec = dict(machine='fresh', tester='test', date='2026-12-18', result='pass', steps=steps,
                   fresh_install=True, used_workarounds=False, installer_sha256=common.file_digest(installer))

        def record(**updates):
            (folder / 'macos.json').write_text(json.dumps({**rec, **updates}))
            return auto.record(TAG, 'macos', installer, root)

        self.assertTrue(record())
        seen = set()
        self.assertTrue(auto.record(TAG, 'macos', installer, root, seen))
        (folder / 'linux.json').write_text(json.dumps(rec))
        self.assertIsNone(auto.record(TAG, 'linux', installer, root, seen))
        self.assertIsNone(record(steps=[]))
        self.assertIsNone(record(installer_sha256=DIGEST))
        self.assertIs(record(result='fail'), False)
        self.assertIs(record(used_workarounds=True), False)
        for raw in (b'fake', shot.read_bytes()[:50], (folder / 'download.png').read_bytes()):
            shot.write_bytes(raw)
            self.assertIsNone(record())
        with Image.open(folder / 'download.png') as same:
            same.save(shot, compress_level=0)
        self.assertIsNone(record())
        Image.new('RGB', (100, 100)).save(shot)
        self.assertIsNone(record())
        shot.unlink()
        self.assertIsNone(record())


class ShipTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.latest, self.draft = release(PREV, False, 1), release(feed=True)
        (self.root / 'again').mkdir()
        (self.root / 'commit').write_text(MERGE + '\n')
        for asset in self.draft['assets']:
            path = self.root / 'again' / asset['name']
            path.write_text(asset['name'])
            asset.update(size=path.stat().st_size, digest='sha256:' + common.file_digest(path))
        identity = auto.identify(self.draft, self.latest)
        self.enterContext(patch.dict(os.environ, APPROVAL='23/1/' + common.digest([TIP, identity]),
                                    GITHUB_SHA=TIP, TAG=TAG, RUNNER_TEMP=str(self.root),
                                    GITHUB_RUN_ID='33', GITHUB_RUN_ATTEMPT='1', GITHUB_ACTOR=common.BOT))
        self.enterContext(patch.object(ship, 'all_items', return_value=[self.draft]))
        self.api = self.enterContext(patch.object(ship, 'api', return_value=self.latest))
        self.enterContext(patch.object(ship, 'workflow_run', return_value=dict(head_sha=TIP, conclusion='success')))
        self.downloads = self.enterContext(patch.object(ship, 'verify_downloads'))
        self.job = dict(name='Authorize Ship 33', conclusion='success')
        self.enterContext(patch.object(ship, 'jobs', return_value=[self.job]))

    def test_protected_receipt_and_publish_by_exact_id(self):
        ship.bind()
        self.downloads.assert_called_once_with(common.published(self.latest))
        message = 'Estimator ' + (self.root / 'commit').read_text()
        self.assertEqual(auto.source(message), MERGE)
        result = dict(self.draft, draft=False, published_at='now', immutable=True)
        self.assertEqual(recovery.receipt(message), ('33', '1', '3', common.digest(common.published(result)), '1',
                                                      common.digest(common.published(self.latest))))
        self.api.side_effect = [dict(state='active'), self.latest, result, result]
        ship.publish()
        self.api.assert_any_call('releases/3', '-X', 'PATCH', '-F', 'draft=false', '-F', 'prerelease=false',
                                 '-f', 'make_latest=true')

    def test_reject_change_before_or_after_checks_and_unconfirmed_dispatch(self):
        for obj, key, value in [(self.draft, 'id', 7), (self.draft, 'body', 'Estimator ' + HEAD),
                                (self.latest, 'id', 2), (self.job, 'name', 'Authorize Ship 34'),
                                (self.job, 'conclusion', 'failure'), (os.environ, 'GITHUB_SHA', BASE),
                                (os.environ, 'GITHUB_ACTOR', 'human')]:
            old, obj[key] = obj[key], value
            with self.assertRaises(Blocked, msg=key):
                ship.bind()
            obj[key] = old
        for asset in self.draft['assets']:
            path = self.root / 'again' / asset['name']
            path.write_text('changed')
            with self.assertRaisesRegex(Blocked, 'Downloaded'):
                ship.bind()
            path.write_text(asset['name'])
        (self.root / 'commit').write_text(HEAD)
        with self.assertRaisesRegex(Blocked, 'source'):
            ship.bind()
        self.draft['assets'][0]['digest'] = 'sha256:' + DIGEST
        self.api.side_effect = [dict(state='active'), self.latest]
        with self.assertRaisesRegex(Blocked, 'approval'):
            ship.publish()
        self.assertFalse(any('PATCH' in c.args for c in self.api.call_args_list))

    def test_unavailable_predecessor_blocks_before_automatic_tag(self):
        self.downloads.side_effect = Blocked('unavailable')
        with self.assertRaisesRegex(Blocked, 'unavailable'):
            ship.bind()
        self.assertEqual((self.root / 'commit').read_text(), MERGE + '\n')

    def test_manual_ship_executes_original_publish_and_preserves_live_gates(self):
        contents = (ROOT / 'workflows/ship.yml').read_text()
        inputs = workflow('ship')[True]['workflow_dispatch']['inputs']
        self.assertEqual([name for name, data in inputs.items() if data['required']], ['tag'])
        self.assertFalse(inputs['approval'].get('default'))
        steps = workflow('ship')['jobs']['publish']['steps']
        self.assertEqual(steps[-2]['if'], "inputs.approval != ''")
        # Execute the final branch with a stub instead of gh.
        branch = steps[-1]['run'].split('rm "$RUNNER_TEMP/releases-key"\n')[1]
        result = subprocess.check_output(['bash', '-ec', 'gh() { echo "$@"; }\n' + branch],
                                         env=dict(APPROVAL='', TAG=TAG, GITHUB_REPOSITORY=common.RELEASES))
        self.assertEqual(result.decode().strip(), f'release edit {TAG} -R {common.RELEASES} --draft=false --prerelease=false --latest')
        # Removing only the optional wiring must recover the live Ship blob, even on shallow CI checkouts.
        contents = re.sub(r'      approval:\n(?:        .*\n){3}', '', contents)
        contents = re.sub(r'      actions: read  # check the originating Auto publish run\n', '', contents)
        contents = re.sub(r'      - name: Bind automatic Ship .*?\n      - name: Push', '      - name: Push', contents, flags=re.S)
        contents = contents.replace('          APPROVAL: ${{ inputs.approval }}\n', '')
        manual = contents[:contents.index('          if [ -n "$APPROVAL" ]')] + '          gh release edit "$TAG" -R "$GITHUB_REPOSITORY" --draft=false --prerelease=false --latest\n'
        raw = manual.encode()
        self.assertEqual(hashlib.sha1(b'blob %d\0' % len(raw) + raw).hexdigest(), 'ab356b62a521fc28d475ca22b839b892363d9343')

    def test_private_read_only_and_no_issue_writers(self):
        for name in ('auto-publish', 'recovery'):
            for job in workflow(name)['jobs'].values():
                self.assertNotIn('issues', job.get('permissions', {}))
        jobs = workflow('auto-publish')['jobs']
        self.assertEqual(jobs['dispatch']['needs'], ['inventory', 'verify'])
        self.assertNotIn('permissions', jobs['verify'])
        action = next(s for s in jobs['verify']['steps'] if s.get('id') == 'estimator')
        self.assertRegex(action['uses'], '@[a-f0-9]{40}$')
        self.assertEqual(action['with']['repositories'], 'Estimator')
        self.assertEqual({v for k, v in action['with'].items() if k.startswith('permission-')}, {'read'})
        self.assertNotIn('GH_TOKEN', jobs['inventory']['steps'][-1]['env'])
