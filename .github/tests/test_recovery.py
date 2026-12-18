"""Offline receipts, hosted job metadata, public downloads and release API fixtures."""
import copy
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
        self.assertEqual(jobs['report']['permissions'], {'contents': 'read', 'issues': 'write'})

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

    def test_public_download_404_and_wrong_bytes_but_not_http_500(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'file').write_bytes(b'wrong')
            for status, error in [(b'404', probe.CustomerFailure), (b'200', probe.CustomerFailure), (b'500', common.Blocked)]:
                with patch.object(subprocess, 'run', return_value=Mock(stdout=status)), self.assertRaises(error):
                    probe.download('file', {'file': dict(sha256='0' * 64)}, root)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.old = release(TAG, False, 5)
        self.target = release(PREV, False, 1)
        self.old['published_at'] = '2026-12-15T00:05:00Z'
        self.prior = common.published(self.target)
        self.current = common.published(self.old)
        self.receipt = dict(context='ship/previous/33/1', description=f'1 {PREV} {common.digest(self.prior)}',
                            created_at='2026-12-15T00:01:00Z')
        self.pair = dict(previous=self.prior, current=self.current, context=self.receipt['context'], commit=BASE)
        env = patch.dict(os.environ, PAIR=json.dumps(self.pair), REASON='Customer startup failed',
                         GITHUB_RUN_ID='123', GITHUB_EVENT_NAME='schedule')
        env.start()
        self.addCleanup(env.stop)

    def test_only_observed_older_immutable_release(self):
        with patch.object(recovery, 'api', return_value=self.target) as api:
            self.assertEqual(recovery.previous(self.current, self.receipt)['previous'], self.prior)
            for change in [dict(draft=True), dict(prerelease=True), dict(immutable=False), dict(published_at=None),
                           dict(tag_name='v5.1.9'), dict(id=4), dict(assets=[])]:
                api.return_value = dict(self.target, **change)
                with self.assertRaises(common.Blocked):
                    recovery.previous(self.current, self.receipt)
            api.return_value = self.target
            for tag in (PREV, 'v5.1.9'):
                with self.assertRaises(common.Blocked):
                    recovery.previous(dict(self.current, tag=tag), self.receipt)

    def test_receipt_must_predate_publication_and_match_exact_ship_job_even_on_failure(self):
        job = dict(name='publish', head_sha=BASE, status='completed', conclusion='failure',
                   started_at='2026-12-15T00:04:00Z', completed_at='2026-12-15T00:06:00Z')
        with patch.object(recovery, 'api', side_effect=lambda p: self.old if p == 'releases/latest' else self.target), \
                patch.object(recovery, 'annotation', return_value=(BASE, 'Estimator ' + BASE)), \
                patch.object(recovery, 'markers', return_value=[self.receipt]), patch.object(recovery, 'summary'), \
                patch.object(recovery, 'output') as out, patch.object(recovery, 'jobs', return_value=[job]) as jobs:
            recovery.discover()
            jobs.assert_called_once_with('33', '1')
            out.assert_any_call('pair', self.pair)
            out.reset_mock()
            job['completed_at'] = '2026-12-15T00:04:59Z'
            recovery.discover()
            out.assert_not_called()
            self.receipt['created_at'] = self.old['published_at']
            recovery.discover()
            out.assert_not_called()

    def test_reported_ship_success_with_unchanged_latest_is_an_error(self):
        event = dict(conclusion='success', id=33, run_attempt=1, run_started_at='2026-12-15T00:00:00Z', head_sha=BASE)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'event.json'
            path.write_text(json.dumps(dict(workflow_run=event)))
            with patch.dict(os.environ, GITHUB_EVENT_NAME='workflow_run', GITHUB_EVENT_PATH=str(path)), \
                    patch.object(recovery, 'api', return_value=self.target), \
                    patch.object(recovery, 'annotation', return_value=(BASE, None)), \
                    self.assertRaisesRegex(common.Blocked, 'reported success'):
                recovery.discover()

    def test_retry_after_failure_and_verify_patch_and_latest(self):
        with patch.object(recovery, 'markers', side_effect=lambda _, prefix: [self.receipt] if prefix == recovery.PRIOR else []), \
                patch.object(recovery, 'verify_downloads') as verify, patch.object(recovery, 'api') as api, \
                patch.object(recovery, 'mark') as mark, patch.object(recovery, 'issue') as issue, patch.object(recovery, 'summary'):
            for answers in ([self.target, self.target], [self.target, self.old, self.old],
                            [self.target, self.old, self.target, self.old]):
                api.side_effect = answers
                with self.assertRaises(common.Blocked):
                    recovery.restore()
                mark.assert_not_called()
            with patch.dict(os.environ, SWITCH='failure'):
                recovery.report()
                self.assertIn('could not verify', issue.call_args.args[1].lower())
            api.reset_mock()
            api.side_effect = [self.target, self.old, self.target, self.target, self.target]
            recovery.restore()
            verify.assert_called_with(self.prior, restored=True)
            api.assert_any_call('releases/1', '-X', 'PATCH', '-f', 'make_latest=true')
            self.assertFalse(any('DELETE' in c.args for c in api.call_args_list))
            mark.assert_called_once()
            with patch.dict(os.environ, SWITCH='success'):
                recovery.report()
                self.assertIn('Restored ' + PREV, issue.call_args.args[1])

    def test_digest_mismatch_stops_before_patch(self):
        def wrong(*args):
            Path(args[args.index('-o') + 1]).write_bytes(b'wrong')
            return b'200'
        with patch.object(recovery, 'run', side_effect=wrong), patch.object(recovery, 'api', return_value=self.target) as api, \
                patch.object(recovery, 'markers', side_effect=[[self.receipt], []]):
            with self.assertRaisesRegex(common.Blocked, 'SHA-256'):
                recovery.restore()
            api.assert_called_once_with('releases/1')

    def test_cannot_replace_target_after_probes_or_repeat_completed_rollback(self):
        other = copy.deepcopy(self.pair)
        other['previous']['id'] = 2
        with patch.object(recovery, 'markers', return_value=[self.receipt]), patch.object(recovery, 'verify_downloads') as verify, \
                patch.object(recovery, 'api', return_value=self.target):
            with patch.dict(os.environ, PAIR=json.dumps(other)), self.assertRaisesRegex(common.Blocked, 'Changed'):
                recovery.restore()
            with self.assertRaisesRegex(common.Blocked, 'Already'):
                recovery.restore()
            verify.assert_not_called()
