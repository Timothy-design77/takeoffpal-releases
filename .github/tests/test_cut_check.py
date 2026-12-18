"""Cut check CLI tests. Only local Git fixtures and a stub model, never a live model or release."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
CHECK = HERE / 'check_cut_check.py'
GENERATE = HERE / 'cut_check.py'
TAG = 'v5.2.2'
NEW = 'a' * 40
OLD = 'b' * 40
MODEL = 'gemini-4-neon-xhigh'


def idea(item, verdict='clearly_obsolete'):
    return dict(item=item, where='Tools menu', reason='Replaced by Quick Tools', verdict=verdict)


class Records(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'cut-check' / TAG
        self.record = self.folder / 'cut-check.json'
        self.markdown = self.folder / 'cut-check.md'

    def write_record(self, **changes):
        self.folder.mkdir(parents=True, exist_ok=True)
        report = dict(schema_version=1, tag=TAG, candidate_commit=NEW, previous_commit=OLD,
                      model=MODEL, model_mode='neon', generated_at='2026-12-18T18:00:00Z',
                      protected_list_found=False, protected_features=['pop-out side panels for dual monitors',
                                                                     'selected model name in chat'],
                      proposals_only=True, statement='This check proposes cuts only and removes nothing.',
                      proposals=[], unclear_for_tim=[])
        report.update(changes)
        self.record.write_text(json.dumps(report))
        self.markdown.write_text('# Front-end cut check\n')

    def check(self, expected, candidate=NEW):
        result = subprocess.run([sys.executable, '-IB', CHECK, TAG, candidate, 'cut-check'],
                                cwd=self.root, capture_output=True, text=True,
                                env=dict(os.environ, RUNNER_TEMP=str(self.root)))
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected:
            self.assertIn('::error::', result.stdout)
        return result.stdout


class Checker(Records):
    def test_missing_blocks(self):
        self.check(1)

    def test_valid_passes(self):
        self.write_record()
        self.check(0)

    def test_self_diff_report_blocks(self):
        self.write_record(previous_commit=NEW)
        self.check(1)

    def test_previous_latest_when_known(self):
        self.write_record()
        (self.root / 'prev').write_text(OLD + '\n')
        self.check(0)
        (self.root / 'prev').write_text('f' * 40 + '\n')
        self.check(1)

    def test_wrong_release_or_metadata_blocks(self):
        for field, value in [('tag', 'v5.2.1'), ('candidate_commit', OLD), ('previous_commit', 'main'),
                             ('schema_version', True), ('model', 'other'), ('model_mode', 'test'),
                             ('generated_at', 'later'), ('protected_list_found', 0), ('proposals_only', 1),
                             ('statement', ''), ('proposals', None), ('unclear_for_tim', ['hidden'])]:
            with self.subTest(field=field):
                self.write_record(**{field: value})
                self.check(1)

    def test_bad_json_or_missing_or_empty_markdown_blocks(self):
        self.write_record()
        self.record.write_text('{')
        self.check(1)
        self.write_record()
        self.markdown.unlink()
        self.check(1)
        self.markdown.write_text(' \n')
        self.check(1)

    def test_removal_and_stripped_protection_block(self):
        proposal = dict(idea('Old tools'), protected=False, needs_tim_yes=False, action='proposal_only')
        for change in [dict(action='remove'), dict(action='applied'), dict(action=None),
                       dict(item='Pop-out side panels'), dict(protected=True), dict(verdict='skip')]:
            with self.subTest(change=change):
                self.write_record(proposals=[{**proposal, **change}])
                self.check(1)

    def test_unclear_printed_and_passes(self):
        proposal = dict(idea('Legacy shortcut', 'unclear'), protected=False, needs_tim_yes=False,
                        action='proposal_only')
        self.write_record(proposals=[proposal], unclear_for_tim=[proposal['item']])
        out = self.check(0)
        self.assertIn('Tim', out)
        self.assertIn('Legacy shortcut', out)
        self.write_record(proposals=[proposal])
        self.check(1)


class Generator(Records):
    def setUp(self):
        super().setUp()
        self.est = self.root / 'estimator'
        self.est.mkdir()
        self.git('init', '-q')
        self.save('frontend/old.ts', 'old button')
        self.save('frontend/keep.ts', 'unchanged')
        self.old = self.commit()
        self.git('mv', 'frontend/old.ts', 'outside.ts')
        self.save('frontend/new.ts', 'new button')
        self.save('site/terms/index.html', 'customer terms')
        self.save('src/estimator/application/page.py', 'launch page')
        self.save('src/estimator/costing/data.py', 'unrelated')
        self.new = self.commit()
        self.stub = self.root / 'model.py'
        self.capture = self.root / 'input'
        gh = self.root / 'gh'
        gh.write_text('#!/bin/sh\ntouch "$GH_CALLED"\nexit 99\n')
        gh.chmod(0o700)

    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org', *args],
                              cwd=self.est, capture_output=True, text=True, check=True).stdout.strip()

    def save(self, name, content):
        path = self.est / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def generate(self, output, status=0):
        self.stub.write_text(f"""from pathlib import Path
assert Path.cwd().stat().st_mode & 0o077 == 0
Path({str(self.capture)!r}).write_bytes(Path('changes.diff').read_bytes())
print({output!r})
raise SystemExit({status})
""")
        env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'],
                   GH_CALLED=str(self.root / 'called'), CUT_CHECK_MODEL_CMD=shlex.join([sys.executable, str(self.stub)]))
        return subprocess.run([sys.executable, '-IB', GENERATE, TAG, self.est, self.new, self.old],
                              cwd=self.root, env=env, capture_output=True, text=True)

    def test_candidate_diff_inventory_protected_items_and_no_writes_to_estimator(self):
        self.save('.github/protected-features.json', json.dumps({'features': [{'name': 'Pinned plans'}]}))
        self.new = self.commit()
        self.save('.github/protected-features.json', 'uncommitted')
        self.save('frontend/new.ts', 'not shipped')
        before = self.git('diff')
        proposals = [idea('Pop-out side panels'), idea('Selected model name in chat'),
                     idea('Pinned plans toggle'), idea('Old shortcut', 'unclear')]
        result = self.generate(json.dumps(dict(proposals=proposals)))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.record.read_text())
        self.assertEqual((data['tag'], data['previous_commit'], data['candidate_commit']), (TAG, self.old, self.new))
        self.assertTrue(data['protected_list_found'])
        self.assertTrue(data['proposals_only'])
        self.assertEqual(data['model_mode'], 'test')
        self.assertEqual(data['unclear_for_tim'], ['Old shortcut'])
        self.assertEqual(len(data['proposals']), 4)
        for index, p in enumerate(data['proposals']):
            self.assertEqual(p['action'], 'proposal_only')
            self.assertIs(p['protected'], index < 3)
            self.assertIs(p['needs_tim_yes'], index < 3)
        md = self.markdown.read_text()
        self.assertIn('Old shortcut', md)
        self.assertIn('Unclear for Tim', md)
        self.assertIn('Pinned plans', md)
        source = self.capture.read_text()
        for part in ['frontend/keep.ts', '-old button', '+new button', '+customer terms', '+launch page', 'Pinned plans']:
            self.assertIn(part, source)
        for part in ['not shipped', 'uncommitted', 'unrelated', 'outside.ts']:
            self.assertNotIn(part, source)
        self.assertEqual(before, self.git('diff'))
        self.assertFalse((self.root / 'called').exists())
        self.assertNotIn('pr create', GENERATE.read_text().lower())
        self.check(1, self.new)  # stubs cannot supply release evidence
        data['model_mode'] = 'neon'
        data['model'] = MODEL
        self.record.write_text(json.dumps(data))
        self.assertIn('Old shortcut', self.check(0, self.new))

    def test_no_ui_changes_still_reviewed_with_built_in_protection(self):
        self.old = self.new
        self.save('README.md', 'docs')
        self.new = self.commit()
        result = self.generate(json.dumps(dict(proposals=[idea('Popout panels'), idea('Chat model label')])))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.record.read_text())
        self.assertFalse(data['protected_list_found'])
        self.assertIn('pop-out side panels', self.capture.read_text())
        self.assertIn('selected model name in chat', self.capture.read_text())
        self.assertNotIn('diff --git', self.capture.read_text())
        self.assertEqual([p['needs_tim_yes'] for p in data['proposals']], [True, True])

    def test_all_lists_aliases_and_escaped_markdown(self):
        self.save('protected-features.json', json.dumps(['Snapping']))
        self.save('frontend/protected-features.json', json.dumps({
            'protected_features': [{'id': 'saved-plans', 'aliases': ['Keep plans']}]}))
        self.new = self.commit()
        result = self.generate(json.dumps(dict(proposals=[
            idea('Snapping'), idea('Saved plans'), idea('Keep plans'), idea('![fake](url)', 'unclear')])))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.record.read_text())
        self.assertEqual([p['protected'] for p in data['proposals']], [True, True, True, False])
        self.assertNotIn('![fake](url)', self.markdown.read_text())

    def test_model_error_or_invalid_output_leaves_no_report(self):
        for output, status in [('{"proposals":[]}', 4), ('bad', 0), ('{"proposals":[],"proposals":[]}', 0),
                               ('{}', 0), ('{"proposals":[{}]}', 0), ('{"proposals":[]} trailing', 0),
                               (json.dumps(dict(proposals=[idea('x', 'remove')])), 0),
                               (json.dumps(dict(proposals=[dict(idea('x'), action='remove')])), 0)]:
            with self.subTest(output=output):
                result = self.generate(output, status)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(self.folder.exists())

    def test_bad_protected_list_or_missing_commit_fails_closed(self):
        self.save('protected-features.json', 'malformed')
        self.new = self.commit()
        for candidate in (self.new, 'd' * 40):
            self.new = candidate
            result = self.generate('{"proposals":[]}')
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(self.folder.exists())
            self.assertFalse(self.capture.exists())


sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_e2e_record import E2ERecord  # noqa: E402  Ship's E2E step harness, which now also runs the cut check gate


class ShipGate(E2ERecord):
    """Ship's fresh-install E2E step runs the front-end cut check gate for every desktop release."""

    def test_missing_report_blocks_release_even_with_passing_e2e_record(self):
        self.record()
        new = self.change('frontend/src/App.tsx')
        self.cut_report = False
        out = self.ship('passing E2E record, no cut-check report: refused', 1, new)
        self.assertIn('Front-end cut check failed - missing cut-check.json or cut-check.md', out)

    def test_missing_report_blocks_release_with_no_front_end_change(self):
        self.cut_report = False
        out = self.ship('no front-end change, no cut-check report: refused', 1,
                        self.change('src/estimator/engine/rules.py'))
        self.assertIn('Front-end cut check failed', out)

    def test_present_report_passes(self):
        self.record()
        out = self.ship('passing E2E record and cut-check report: passes', 0, self.change('frontend/src/App.tsx'))
        self.assertIn('Front-end cut check passed for v5.3.0', out)
        out = self.ship('no front-end change, cut-check report present: passes', 0,
                        self.change('src/estimator/engine/rules.py'))
        self.assertIn('Front-end cut check passed for v5.3.0', out)

    def test_report_for_another_build_blocks(self):
        self.record()
        new = self.change('frontend/src/App.tsx')
        self.cut_report = False
        self.write_cut_report('c' * 40, self.prev)
        self.ship('cut-check report of another commit: refused', 1, new)

    def test_unclear_items_are_listed_and_do_not_block(self):
        self.record()
        new = self.change('frontend/src/App.tsx')
        self.cut_report = False
        unclear = {'item': 'Legacy Units option', 'where': 'Settings', 'reason': 'Maybe replaced', 'verdict': 'unclear',
                   'protected': False, 'needs_tim_yes': False, 'action': 'proposal_only'}
        self.write_cut_report(new, self.prev, proposals=[unclear], unclear_for_tim=['Legacy Units option'])
        out = self.ship('unclear cut listed for Tim: passes', 0, new)
        self.assertIn('Unclear for Tim', out)
        self.assertIn('Legacy Units option', out)

    def test_unclear_item_outside_cp1252_does_not_block_on_windows_leg(self):
        """Windows legs redirect stdout as cp1252; an unclear item with an arrow must still be listed, not crash."""
        self.record()
        new = self.change('frontend/src/App.tsx')
        self.cut_report = False
        unclear = {'item': 'Tools → Legacy Units option', 'where': 'Settings', 'reason': 'Maybe replaced',
                   'verdict': 'unclear', 'protected': False, 'needs_tim_yes': False, 'action': 'proposal_only'}
        self.write_cut_report(new, self.prev, proposals=[unclear], unclear_for_tim=[unclear['item']])
        (self.root / 'verified').mkdir(exist_ok=True)
        (self.root / 'verified/commit').write_text(new + '\n')
        (self.root / 'prev').write_text(self.prev + '\n')
        launcher = ('import io, runpy, sys; sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="cp1252"); '
                    'sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")')
        step = subprocess.run([sys.executable, '-I', '-c', launcher, str(self.checkout / '.github/check-e2e-record.py'),
                               'v5.3.0', 'macos', str(self.installer), str(self._changed_all()), 'e2e'],
                              cwd=self.checkout, capture_output=True,
                              env={**os.environ, 'RUNNER_TEMP': str(self.root), 'PYTHONIOENCODING': 'cp1252'})
        out = (step.stdout + step.stderr).decode('utf-8', 'replace')
        self.assertEqual(step.returncode, 0, out)
        self.assertIn('Unclear for Tim', out)

    def _changed_all(self):
        path = self.root / 'changed-all.txt'
        path.write_text('ALL\n')
        return path

    def test_unknown_previous_latest_blocks_in_ship(self):
        self.record()
        new = self.change('frontend/src/App.tsx')
        (self.root / 'verified').mkdir(exist_ok=True)
        (self.root / 'verified/commit').write_text(new + '\n')
        (self.root / 'prev').unlink(missing_ok=True)
        self.cut_report = False
        self.write_cut_report(new, self.prev)
        result = subprocess.run([sys.executable, '-I', str(self.checkout / '.github/check-e2e-record.py'),
                                 'v5.3.0', 'macos', str(self.installer), str(self._changed_all()), 'e2e'],
                                cwd=self.checkout, capture_output=True, text=True,
                                env={**os.environ, 'RUNNER_TEMP': str(self.root)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('Front-end cut check failed', result.stdout)  # unknown, or resolved from Latest's installer and different


    def test_web_records_do_not_need_a_cut_check(self):
        source = (HERE / 'check-e2e-record.py').read_text()
        self.assertIn("if platform != 'web' and cut_check(tag):", source)


if __name__ == '__main__':
    unittest.main()

def fake_appimage(folder, commit):
    """An AppImage-like file: runtime bytes holding an old 'hsqs' (major 1), then a zstd SquashFS with build-manifest.json."""
    root = folder / 'sqroot'
    root.mkdir()
    (root / 'build-manifest.json').write_text(json.dumps({'source_commit': commit}))
    fs = folder / 'fs.squashfs'
    subprocess.run(['mksquashfs', str(root), str(fs), '-comp', 'zstd', '-noappend', '-quiet'], check=True)
    image = folder / 'TakeoffPal-Linux-x86_64.AppImage'
    image.write_bytes(b'\x7fELF runtime' + b'hsqs' + b'\0' * 24 + b'\x01\x00' + b'\0' * 64 + fs.read_bytes())
    return image.read_bytes()


class InstallerFallback(unittest.TestCase):
    """v5.2.0's tag has no Estimator line: Ship reads the commit from Latest's published Linux AppImage."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def serve(self, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(inner):
                inner.send_response(200 if body is not None else 404)
                inner.end_headers()
                inner.wfile.write(body or b'')

            def log_message(inner, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/TakeoffPal-Linux-x86_64.AppImage'

    def resolve(self, url):
        import urllib.request
        spec = importlib.util.spec_from_file_location('check_cut_check', CHECK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        real = urllib.request.urlopen
        urllib.request.urlopen = lambda _url, timeout=None: real(url, timeout=timeout)
        try:
            return module.previous_from_latest_installer()
        finally:
            urllib.request.urlopen = real

    @unittest.skipUnless(shutil.which('mksquashfs') and (shutil.which('7z') or shutil.which('7zz')), 'needs mksquashfs and 7z')
    def test_reads_source_commit_from_latest_installer(self):
        self.assertEqual(self.resolve(self.serve(fake_appimage(self.root, OLD))), OLD)

    def test_unreadable_installer_resolves_nothing(self):
        self.assertEqual(self.resolve(self.serve(None)), '')
        self.assertEqual(self.resolve(self.serve(b'not an appimage hsqs')), '')


@unittest.skipUnless(shutil.which('mksquashfs') and (shutil.which('7z') or shutil.which('7zz')), 'needs mksquashfs and 7z')
class Pipeline(unittest.TestCase):
    """apartmentserver's timer run: a request becomes a pushed cut-check/<tag> branch with only the report."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.est = self.root / 'est'
        self.est.mkdir()
        self.git(self.est, 'init', '-q', '-b', 'main')
        (self.est / 'frontend').mkdir()
        (self.est / 'frontend/App.tsx').write_text('old')
        self.old = self.commit()
        (self.est / 'frontend/App.tsx').write_text('new')
        self.new = self.commit()
        self.remote = self.root / 'remote.git'
        self.git(self.root, 'init', '-q', '--bare', '-b', 'main', str(self.remote))
        self.rel = self.root / 'rel'
        # Copy the working files instead of cloning: CI checks out a shallow merge commit.
        self.rel.mkdir()
        shutil.copytree(HERE, self.rel / '.github', ignore=shutil.ignore_patterns('__pycache__'))
        self.git(self.rel, 'init', '-q', '-b', 'main')
        self.git(self.rel, 'add', '.')
        self.git(self.rel, 'commit', '-qm', 'releases fixture')
        self.git(self.rel, 'remote', 'add', 'origin', str(self.remote))
        self.git(self.rel, 'push', '-q', 'origin', 'HEAD:refs/heads/main')
        self.git(self.rel, 'checkout', '-q', '--orphan', 'cut-check-requests')
        self.git(self.rel, 'rm', '-rfq', '.')
        (self.rel / 'cut-check-requests.json').write_text(json.dumps([{'tag': TAG, 'candidate_commit': self.new}]))
        self.git(self.rel, 'add', 'cut-check-requests.json')
        self.git(self.rel, 'commit', '-qm', 'requests')
        self.git(self.rel, 'push', '-q', 'origin', 'cut-check-requests')
        self.git(self.rel, 'checkout', '-q', '-f', 'main')
        stub = self.root / 'model.py'
        stub.write_text('print(' + repr(json.dumps({'proposals': [idea('Old menu', 'unclear')]})) + ')\n')
        self.stub = shlex.join([sys.executable, str(stub)])

    def git(self, cwd, *args):
        return subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org', *args],
                              cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self):
        self.git(self.est, 'add', '.')
        self.git(self.est, 'commit', '-qm', 'fixture')
        return self.git(self.est, 'rev-parse', 'HEAD')

    def pipeline(self, latest_body):
        image = Path(tempfile.mkdtemp(dir=self.root))
        body = fake_appimage(image, self.old) if latest_body else None

        class Handler(BaseHTTPRequestHandler):
            def do_GET(inner):
                if inner.path.endswith('/releases/latest'):
                    inner.send_response(200)
                    inner.end_headers()
                    inner.wfile.write(json.dumps({'tag_name': 'v5.2.0', 'assets': [{
                        'name': 'TakeoffPal-Linux-x86_64.AppImage',
                        'browser_download_url': f'http://127.0.0.1:{inner.server.server_port}/latest.AppImage'}]}).encode())
                    return
                inner.send_response(200 if body is not None else 404)
                inner.end_headers()
                inner.wfile.write(body or b'')

            def log_message(inner, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            code = ('import runpy, sys, urllib.request\n'
                    'real = urllib.request.urlopen\n'
                    'base = sys.argv[1]\n'
                    'urllib.request.urlopen = lambda url, timeout=None: real(base + ("/releases/latest"'
                    ' if "api.github.com" in url else "/latest.AppImage"), timeout=timeout)\n'
                    'sys.argv = sys.argv[2:]\n'
                    'runpy.run_path(sys.argv[0], run_name="__main__")\n')
            return subprocess.run([sys.executable, '-IB', '-c', code, f'http://127.0.0.1:{server.server_port}',
                                   str(HERE / 'cut_check_pipeline.py'), str(self.rel), str(self.est)],
                                  capture_output=True, text=True, env=dict(os.environ, CUT_CHECK_MODEL_CMD=self.stub))
        finally:
            server.shutdown()
            server.server_close()

    def test_request_becomes_report_branch(self):
        result = self.pipeline(True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.git(self.root, '--git-dir', str(self.remote), 'rev-parse', '--verify', f'refs/heads/cut-check/{TAG}')
        changed = self.git(self.root, '--git-dir', str(self.remote), 'diff', '--name-only', 'main', f'cut-check/{TAG}')
        self.assertEqual(sorted(changed.split()), [f'cut-check/{TAG}/cut-check.json', f'cut-check/{TAG}/cut-check.md'])
        report = json.loads(self.git(self.root, '--git-dir', str(self.remote), 'show',
                                     f'cut-check/{TAG}:cut-check/{TAG}/cut-check.json'))
        self.assertEqual((report['candidate_commit'], report['previous_commit']), (self.new, self.old))
        again = self.pipeline(True)
        self.assertNotIn('pushed', again.stdout)

    def test_unresolved_previous_pushes_nothing(self):
        result = self.pipeline(False)
        self.assertIn('unresolved', result.stdout)
        self.assertEqual(self.git(self.root, '--git-dir', str(self.remote), 'for-each-ref', '--format=%(refname)',
                                  'refs/heads/cut-check/'), '')
