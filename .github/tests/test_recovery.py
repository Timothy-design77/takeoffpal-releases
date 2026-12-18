"""Offline receipts, hosted job metadata, public downloads and release API fixtures."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import customer_probe as probe
import recovery
import release_common as common
from test_auto_publish import BASE, PREV, TAG, release, workflow


def job(which, platform='windows', marker='Customer installation failed'):
    return dict(name=f'{which} {platform}', status='completed', conclusion='failure',
                steps=[dict(name='Probe public Latest', status='completed', conclusion='failure'),
                       dict(name=marker, status='completed', conclusion='success')])


class ProbeTests(unittest.TestCase):
    def test_two_completed_matching_classified_failures_only(self):
        for marker in recovery.SIGNALS:
            first, second = job('first', marker=marker), job('second', marker=marker)
            self.assertIn(marker, recovery.reproduced([first, second]))
            for other in [first, job('second', 'macos', marker), job('second', marker='checkout'),
                          dict(second, status='in_progress'), dict(second, conclusion='cancelled'),
                          dict(second, steps=second['steps'][1:]), dict(second, steps=second['steps'][:1])]:
                self.assertFalse(recovery.reproduced([first, other]))
            second['steps'][1]['status'] = 'in_progress'
            self.assertFalse(recovery.reproduced([first, second]))
        self.assertFalse(recovery.reproduced([job('first'), job('second', marker='Customer startup failed')]))

    def test_workflow_is_read_only_on_public_installer_runners(self):
        jobs = workflow('recovery')['jobs']
        self.assertEqual(jobs['probe']['permissions'], {'contents': 'read'})
        self.assertEqual(jobs['probe']['strategy']['matrix']['sample'], ['first', 'second'])
        self.assertEqual({step['name'] for step in jobs['probe']['steps'] if step.get('name', '').startswith('Customer')},
                         recovery.SIGNALS)
        self.assertIn('confirmed', jobs['restore']['if'])
        self.assertEqual(jobs['restore']['concurrency'], dict(group='ship', queue='max'))
        self.assertIn('always()', jobs['report']['if'])
        self.assertEqual(jobs['report']['permissions'], {'contents': 'read'})

    def test_install_failures_and_timeouts_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            with patch.object(subprocess, 'run', return_value=Mock(returncode=2)):
                with self.assertRaisesRegex(probe.CustomerFailure, 'install'):
                    probe.install('windows', Path(tmp) / 'setup.exe', {})
            with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('setup', 60)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    probe.install('windows', Path(tmp) / 'setup.exe', {})

    def test_linux_archive_only_installs_verified_appimage(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)):
            path = Path(tmp) / common.ARCHIVE
            name = common.INSTALLERS['linux']
            raw = b'installer'
            meta = {name: dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())}
            for mode in [0o644, 0o755]:
                with tarfile.open(path, 'w:gz') as archive:
                    member = tarfile.TarInfo(name)
                    member.size, member.mode = len(raw), mode
                    archive.addfile(member, io.BytesIO(raw))
                if mode == 0o644:
                    with self.assertRaisesRegex(probe.CustomerFailure, 'install'):
                        probe.install('linux', path, meta)
                else:
                    exe, = probe.install('linux', path, meta)
                    self.assertEqual(Path(exe).read_bytes(), raw)

    @patch.object(probe.time, 'sleep')
    def test_startup_exit_failure_and_busy_job(self, sleep):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'session'
            app = Mock()
            app.poll.return_value = 1
            with self.assertRaisesRegex(probe.CustomerFailure, 'startup'):
                probe.startup(app, path)
            app.poll.return_value = None
            with self.assertRaises(TimeoutError):
                probe.startup(app, path)
            path.write_text('{}')
            with patch.object(probe, 'call', return_value=dict(status='failed')):
                with self.assertRaisesRegex(probe.CustomerFailure, 'startup'):
                    probe.startup(app, path)
            with patch.object(probe, 'call', return_value=dict(processing_run_id='busy', project_path=tmp)):
                with self.assertRaises(TimeoutError):
                    probe.completed_job({}, dict(project_id='1'))
            with patch.object(probe, 'call', return_value=dict(processing_run_id=None, project_path=tmp, project_id='1')):
                self.assertEqual(probe.completed_job({}, dict(project_id='1')), ('1', Path(tmp).resolve()))

    @patch.object(probe, 'latest_link', return_value='direct')
    def test_public_download_404_and_wrong_bytes_but_not_http_500(self, link):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'file').write_bytes(b'wrong')
            for status, error in [(b'404', probe.CustomerFailure), (b'200', probe.CustomerFailure), (b'500', common.Blocked)]:
                with patch.object(subprocess, 'run', return_value=Mock(stdout=status)), self.assertRaises(error):
                    probe.download(TAG, 'file', {'file': dict(sha256='0' * 64)}, root)


    def test_stale_redirect_is_never_a_customer_failure_and_propagation_retries(self):
        url = f'https://github.com/{common.RELEASES}/releases/download/{TAG}/file'
        with patch.object(common, 'run', side_effect=[b'old', b'old', common.Blocked('timeout'), url.encode()]), \
                patch.object(common.time, 'sleep') as sleep, patch.object(subprocess, 'run') as download:
            with self.assertRaises(common.Blocked):
                probe.download(TAG, 'file', {}, Path('.'))
            download.assert_not_called()
            self.assertEqual(common.latest_link(TAG, 'file', attempts=3), url)
            self.assertEqual(sleep.call_count, 2)

    def test_headless_launch_uses_windows_build_directory(self):
        command = ['/build/runtime/python.exe', '-B']
        with patch.object(subprocess, 'Popen') as launch, patch.object(probe, 'startup', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                probe.exercise(command, Path('.'), 'fixture')
            args = launch.call_args
            self.assertEqual(args.kwargs['cwd'], Path('/build'))
            self.assertEqual(args.args[0][2:5], ['--no-browser', '--port', '0'])

    def test_clean_early_exit_and_partial_session_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(probe.time, 'sleep'):
            path = Path(tmp) / 'session'
            path.write_text('{}')
            app = Mock()
            app.poll.return_value = 0
            with self.assertRaises(common.Blocked):
                probe.startup(app, path)
            app.poll.return_value = None
            with patch.object(Path, 'read_bytes', side_effect=[b'{', b'{}']), \
                    patch.object(probe, 'call', return_value=dict(status='ready')):
                self.assertEqual(probe.startup(app, path), {})

    def test_project_server_error_only_on_specific_operation(self):
        session = dict(origin='http://127.0.0.1:1', token='fixture')
        error = probe.urllib.error.HTTPError('', 500, '', {}, None)
        with patch.object(probe.urllib.request, 'urlopen', side_effect=error):
            for route in ('project/open', 'project/create'):
                with self.assertRaisesRegex(probe.CustomerFailure, route):
                    probe.call(session, route)
            with self.assertRaises(probe.urllib.error.HTTPError):
                probe.call(session, 'license')

    def test_saved_job_409_and_503_require_same_failure_on_both_runners(self):
        session = dict(origin='http://127.0.0.1:1', token='fixture')
        for route in ('project/open', 'project/create'):
            for code in (409, 503):
                error = probe.urllib.error.HTTPError('', code, '', {}, None)
                with self.subTest(route=route, status=code), patch.object(probe.urllib.request, 'urlopen', side_effect=error):
                    with self.assertRaisesRegex(probe.CustomerFailure, f'{route}/{code}'):
                        probe.call(session, route)
                    with self.assertRaises(probe.urllib.error.HTTPError):
                        probe.call(session, 'startup')
                    operation = 'Customer ' + route.replace('/', ' ') + ' failed'
                    signal = f'{operation} ({code})'
                    first = job('first', marker=signal)
                    self.assertTrue(recovery.reproduced([first, job('second', marker=signal)]))
                    self.assertFalse(recovery.reproduced([first, job('second', marker=operation)]))
                    other = signal.replace(str(code), '503' if code == 409 else '409')
                    self.assertFalse(recovery.reproduced([first, job('second', marker=other)]))


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.old = release(TAG, False, 5)
        self.target = release(PREV, False, 1)
        self.old['published_at'] = '2026-12-15T00:05:00Z'
        self.prior = common.published(self.target)
        self.current = common.published(self.old)
        expected = common.digest(self.current)
        self.message = f'Estimator {BASE}\nAuto Ship 33/1 5 {expected} 1 {common.digest(self.prior)}'
        self.pair = dict(previous=self.prior, current=self.current, expected=expected, matched=True, commit=BASE)
        self.enterContext(patch('sys.stdout'))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, PAIR=json.dumps(self.pair), REASON='Customer startup failed',
                                    PROBE_CONFIGURED='true', GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1', GITHUB_EVENT_NAME='schedule',
                                    GITHUB_STEP_SUMMARY=str(self.tmp / 'summary'), GITHUB_OUTPUT=str(self.tmp / 'out')))
        self.row = dict(id=33, run_attempt=1, head_sha=BASE, actor=dict(login=common.BOT), event='workflow_dispatch',
                        conclusion='success')
        self.job = dict(id=19, name='publish', head_sha=BASE, status='completed', conclusion='success',
                        started_at='2026-12-15T00:04:00Z', completed_at='2026-12-15T00:06:00Z')
        def mock(name, **kw):
            return self.enterContext(patch.object(recovery, name, **kw))
        self.run = mock('workflow_run', return_value=self.row)
        self.jobs = mock('jobs', return_value=[self.job])
        self.api = mock('api', side_effect=lambda path: self.old if path == 'releases/latest' else self.target)
        self.annotation = mock('annotation', return_value=(BASE, self.message))
        self.markers = mock('markers', return_value=[])
        self.mark = mock('mark')
        self.out = mock('output')

    def test_manual_receipt_bound_to_one_immutable_release(self):
        self.annotation.return_value = BASE, None
        self.row['actor']['login'] = 'Timothy-design77'
        rows = [self.row]
        self.api.side_effect = lambda path: self.old if path == 'releases/tags/' + TAG else dict(workflow_runs=rows)
        line = f"2026-12-15T00:05:00.123Z https://github.com/{common.RELEASES}/releases/tag/{TAG}\n".encode()
        with patch.object(recovery, 'run', return_value=line) as log:
            self.assertTrue(recovery.approved(self.old))
            changed = [dict(self.old['assets'][0], digest='sha256:' + '0' * 64), *self.old['assets'][1:]]
            for change in [dict(id=8, tag_name='v5.2.3'), dict(id=8), dict(assets=changed)]:
                with self.subTest(keys=list(change)):
                    self.assertFalse(recovery.approved(dict(self.old, **change)))
            log.return_value = line + line.replace(TAG.encode(), b'v5.2.3')
            self.assertFalse(recovery.approved(self.old))
            log.return_value = line
            rows.append(dict(self.row, id=99))
            self.assertFalse(recovery.approved(self.old))

    def test_manual_success_requires_matching_publish_job_for_predecessor(self):
        self.annotation.return_value = BASE, 'Estimator ' + BASE
        self.row['actor']['login'] = 'Timothy-design77'
        self.api.side_effect = [dict(workflow_runs=[self.row]), self.old]
        line = f"2026-12-15T00:05:00.123Z https://github.com/{common.RELEASES}/releases/tag/{TAG}\n".encode()
        with patch.object(recovery, 'run', return_value=line):
            self.assertTrue(recovery.approved(self.old))
        self.api.side_effect = None
        self.api.return_value = dict(workflow_runs=[self.row])
        self.row['conclusion'] = 'failure'
        self.assertFalse(recovery.approved(self.old))
        self.row['conclusion'] = 'success'
        self.job['completed_at'] = '2026-12-15T00:04:59Z'
        self.assertFalse(recovery.approved(self.old))
        with patch.dict(os.environ, PROBE_CONFIGURED='false'), self.assertRaisesRegex(common.Blocked, 'credential'):
            recovery.ready(self.old)
        self.api.return_value = dict(state='disabled_manually')
        with self.assertRaisesRegex(common.Blocked, 'not active'):
            recovery.ready(self.old)

    def test_unverified_intervening_release_and_spoofed_probes_never_approved(self):
        self.api.side_effect = None
        self.api.return_value = dict(state='active')
        with self.assertRaisesRegex(common.Blocked, 'approval'):
            recovery.ready(self.old)
        marker = dict(context='ship/probed/5', description='77/1')
        self.markers.return_value = [marker, marker]
        self.assertFalse(recovery.approved(self.old))
        self.jobs.return_value = [dict(name='Verify ' + self.pair['expected'], conclusion='success')]
        recovery.ready(self.old)
        self.run.assert_called_with('recovery', '77', '1')
        self.row['conclusion'] = 'failure'
        self.assertFalse(recovery.approved(self.old))

    def test_workflow_identity_requires_main_and_expected_repository_and_path(self):
        row = dict(path='.github/workflows/recovery.yml', head_repository=dict(full_name=common.RELEASES),
                   head_branch='main', head_sha=BASE)
        with patch.object(common, 'api', return_value=row) as api:
            self.assertEqual(common.workflow_run('recovery', '77', '1'), row)
            for change in [dict(head_branch='other'), dict(path='untrusted'), dict(head_repository=dict(full_name='fork'))]:
                api.return_value = dict(row, **change)
                with self.assertRaises(common.Blocked):
                    common.workflow_run('recovery', '77', '1')

    def test_never_probe_manual_ship_event_or_scheduled_manual_latest(self):
        path = self.tmp / 'event'
        path.write_text(json.dumps(dict(workflow_run=dict(actor=dict(login='Timothy-design77')))))
        with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_run', GITHUB_EVENT_PATH=str(path)):
            recovery.discover()
        self.api.assert_not_called()
        for message in (None, 'Estimator ' + BASE):
            self.annotation.return_value = BASE, message
            recovery.discover()
        self.out.assert_not_called()

    @patch.object(recovery, 'approved', return_value=True)
    def test_real_publish_window_even_when_ship_reports_failure(self, approved):
        self.row['conclusion'] = 'failure'
        recovery.discover()
        self.out.assert_any_call('pair', self.pair)
        self.run.assert_called_with('ship', '33', '1')
        self.row['actor']['login'] = 'human'
        with self.assertRaisesRegex(common.Blocked, 'automatic Ship'):
            recovery.discover()
        self.row['actor']['login'] = common.BOT
        self.job['completed_at'] = '2026-12-15T00:04:59Z'
        with self.assertRaisesRegex(common.Blocked, 'publish job'):
            recovery.discover()

    def test_inconclusive_is_red_and_bounded_by_distinct_runs(self):
        with patch.dict(os.environ, RESULT='failure'), self.assertRaisesRegex(common.Blocked, 'inconclusive'):
            recovery.classify()
        self.mark.assert_called_once()
        self.assertIn('Latest unchanged', (self.tmp / 'summary').read_text())
        self.markers.return_value = [dict(context='ship/inconclusive/5', target_url=str(i)) for i in (1, 2)]
        recovery.discover()
        self.out.assert_not_called()

    def test_different_published_bytes_trigger_recovery_without_running_them(self):
        self.assertIn('.matched', workflow('recovery')['jobs']['probe']['if'])
        pair = dict(self.pair, matched=False, expected='1' * 64)
        with patch.dict(os.environ, RESULT='skipped', PAIR=json.dumps(pair)):
            recovery.classify()
        self.out.assert_called_once_with('confirmed', True)
        self.mark.assert_not_called()

    @patch.object(recovery, 'approved', return_value=True)
    def test_malformed_automatic_release_is_discovered_and_restored(self, approved):
        files = self.old['assets']
        for assets in [files[1:], files + [dict(files[0], name='extra')],
                       [dict(files[0], digest='sha256:' + '0' * 64), *files[1:]]]:
            with self.subTest(count=len(assets)), patch.object(recovery, 'verify_downloads') as verify:
                bad = dict(self.old, assets=assets)
                self.api.side_effect = [bad, self.target]
                recovery.discover()
                pair = self.out.call_args_list[-2].args[1]
                self.assertFalse(pair['matched'])
                later = dict(bad, assets=[dict(a, download_count=9) for a in assets])
                self.api.side_effect = [bad, self.target, later, self.target, self.target, self.target]
                with patch.dict(os.environ, PAIR=json.dumps(pair), RESULT='skipped'):
                    recovery.classify()
                    self.out.assert_called_with('confirmed', True)
                    recovery.restore()
                verify.assert_called_with(self.prior, restored=True)
                self.api.assert_any_call('releases/1', '-X', 'PATCH', '-f', 'make_latest=true')

    @patch.object(recovery, 'approved', return_value=True)
    def test_immutable_exact_older_predecessor_reverified_before_restore(self, approved):
        for change in [dict(draft=True), dict(prerelease=True), dict(immutable=False), dict(published_at=None),
                       dict(tag_name='v5.1.9'), dict(id=4), dict(assets=[])]:
            self.api.side_effect = [self.old, dict(self.target, **change)]
            with self.assertRaises(common.Blocked):
                recovery.restore()
        self.api.side_effect = [self.old, self.target]
        approved.return_value = False
        with self.assertRaisesRegex(common.Blocked, 'predecessor'):
            recovery.restore()
        self.assertFalse(any('PATCH' in c.args for c in self.api.call_args_list))

    @patch.object(recovery, 'approved', return_value=True)
    def test_rollback_checks_latest_patch_result_and_handles_duplicate_observations(self, approved):
        with patch.object(recovery, 'verify_downloads') as verify:
            for answers in ([self.target], [self.old, self.old], [self.old, self.target, self.old]):
                self.api.side_effect = [self.old, self.target, *answers]
                with self.assertRaises(common.Blocked):
                    recovery.restore()
                self.mark.assert_not_called()
            self.api.side_effect = [self.old, self.target, self.old, self.target, self.target, self.target]
            recovery.restore()
            verify.assert_called_with(self.prior, restored=True)
            self.api.assert_any_call('releases/1', '-X', 'PATCH', '-f', 'make_latest=true')
            self.assertFalse(any('DELETE' in c.args for c in self.api.call_args_list))
            self.mark.assert_called_once()
            self.markers.return_value = [dict(context='ship/restored/5')] * 2
            self.api.side_effect = [self.old, self.target]
            with self.assertRaisesRegex(common.Blocked, 'Already'):
                recovery.restore()

    def test_rollback_reports_red_with_summary_for_both_outcomes(self):
        for result, phrase in [('failure', 'Could not verify'), ('success', 'Restored ' + PREV)]:
            with patch.dict(os.environ, SWITCH=result), self.assertRaisesRegex(common.Blocked, 'rollback'):
                recovery.report()
            self.assertIn(phrase, (self.tmp / 'summary').read_text())

    @patch.object(recovery, 'approved', return_value=True)
    def test_digest_mismatch_stops_before_patch(self, approved):
        def wrong(*args):
            Path(args[args.index('-o') + 1]).write_bytes(b'wrong')
            return b'200'
        with patch.object(recovery, 'run', side_effect=wrong):
            with self.assertRaisesRegex(common.Blocked, 'SHA-256'):
                recovery.restore()
            self.assertFalse(any('PATCH' in c.args for c in self.api.call_args_list))
