"""Probe a synthetic saved job on disposable runners. No write token or proof uploads."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_common import ARCHIVE, INSTALLERS, file_digest, latest_link, require


class CustomerFailure(Exception):
    """A specific observed result, never an inferred error from a runner timeout."""


def download(tag, name, meta, root):
    dest = root / name
    url = latest_link(tag, name)
    response = subprocess.run(['curl', '-sSL', '--max-time', '240', '--retry', '2', '-w', '%{http_code}',
                               '-o', str(dest), url], check=True, capture_output=True)
    if response.stdout in (b'404', b'410'):
        raise CustomerFailure('missing')
    require(response.stdout == b'200', 'Download inconclusive')
    if file_digest(dest) != meta[name]['sha256'] or dest.stat().st_size != meta[name]['bytes']:
        raise CustomerFailure('digest')
    return dest


def install(platform, path, meta):
    if platform == 'windows':
        root = Path(os.environ['LOCALAPPDATA']) / 'Programs/Estimator'
        require(not root.exists(), 'Not a fresh user')
        result = subprocess.run([str(path), '/S'], capture_output=True, timeout=300)
        builds = [p for p in (root / 'versions').glob('*') if re.fullmatch('[a-f0-9]{40}', p.name)]
        if result.returncode or len(builds) != 1:
            raise CustomerFailure('install')
        exe, app = builds[0] / 'runtime/python.exe', builds[0] / 'app/launch.pyc'
        if not exe.is_file() or not app.is_file():
            raise CustomerFailure('install')
        return [str(exe), '-B', '-I', '-S', str(app)]
    if platform == 'macos':
        mount = path.parent / 'mounted'
        result = subprocess.run(['hdiutil', 'attach', '-nobrowse', '-readonly', '-mountpoint', str(mount), str(path)],
                                capture_output=True, timeout=120)
        if result.returncode:
            if any(msg in result.stderr.lower() for msg in (b'not recognized', b'checksum error', b'no mountable')):
                raise CustomerFailure('install')
            raise RuntimeError('Disk service inconclusive')
        apps = list(mount.glob('*.app'))
        if len(apps) != 1:
            raise CustomerFailure('install')
        dest = Path('/Applications/Takeoff Pal.app')
        require(not dest.exists(), 'Not a fresh user')
        subprocess.run(['ditto', str(apps[0]), str(dest)], check=True, capture_output=True)
        subprocess.run(['hdiutil', 'detach', str(mount)], check=True, capture_output=True)
        exe = dest / 'Contents/MacOS/TakeoffPal'
    else:
        # The download page serves the tarball. Never extract archive paths.
        name = INSTALLERS['linux']
        exe = Path.home() / 'Applications' / name
        exe.parent.mkdir(exist_ok=True)
        try:
            with tarfile.open(path, 'r:gz') as archive:
                members = archive.getmembers()
                if (len(members) != 1 or members[0].name != name or not members[0].isfile()
                        or members[0].mode != 0o755 or members[0].size != meta[name]['bytes']):
                    raise CustomerFailure('install')
                with exe.open('xb') as stream:
                    shutil.copyfileobj(archive.extractfile(members[0]), stream)
        except (tarfile.TarError, EOFError):
            raise CustomerFailure('install')
        if file_digest(exe) != meta[name]['sha256']:
            raise CustomerFailure('install')
        exe.chmod(0o755)
    if not exe.is_file() or not os.access(exe, os.X_OK):
        raise CustomerFailure('install')
    return [str(exe)]


def call(session, route, data=None):
    origin = session['origin']
    require(re.fullmatch(r'http://127\.0\.0\.1:[0-9]+', origin), 'Invalid local app origin')
    body = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request(origin + '/api/v1/' + route, data=body,
                                     headers={'X-Estimator-Session': session['token'], 'Origin': origin,
                                              'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if route in ('project/create', 'project/open'):
            if error.code == 500:
                raise CustomerFailure(route)
            if error.code in (409, 503):
                raise CustomerFailure(f'{route}/{error.code}')
        raise


def startup(process, path):
    for _ in range(150):
        code = process.poll()
        if code is not None:
            # External termination and resource pressure are not app failures.
            require(code not in (0, -9, -15, 137, 143), 'No confirmed startup failure')
            raise CustomerFailure('startup')
        if path.exists() and path.stat().st_size:
            try:
                session = json.loads(path.read_bytes())
                status = call(session, 'startup')['status']
            except (urllib.error.URLError, json.JSONDecodeError):
                status = None
            if status == 'ready':
                return session
            if status == 'failed':
                raise CustomerFailure('startup')
        time.sleep(1)
    raise TimeoutError('Startup inconclusive')


def completed_job(session, answer):
    # Never compare a default/empty snapshot, an HTTP error, or a busy session.
    for _ in range(120):
        current = call(session, 'session')
        if current['processing_run_id'] is None:
            require(answer['project_id'] and current['project_path'] and answer['project_id'] == current['project_id'],
                    'Incomplete or changing job result')
            return answer['project_id'], Path(current['project_path']).resolve()
        time.sleep(1)
    raise TimeoutError('Processing unfinished')


def exercise(command, root, key):
    require(key, 'Missing test key')
    for attempt in (1, 2):
        path = root / f'session-{attempt}.json'
        cwd = Path(command[0]).parent
        if cwd.name == 'runtime':
            cwd = cwd.parent
        with subprocess.Popen([*command, '--no-browser', '--port', '0', '--new-window', '--session-file', str(path)],
                              cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env={**os.environ, 'APPIMAGE_EXTRACT_AND_RUN': '1'}) as app:
            try:
                session = startup(app, path)
                if attempt == 1:
                    call(session, 'consent', {'choice': 'accepted', 'shown_text_sha256': '0' * 64})
                    require(call(session, 'license', {'key': key})['allowed'] is True, 'License inconclusive')
                    before = completed_job(session, call(session, 'project/create', {'name': 'Release probe'}))
                    require(before[1].is_file(), 'Missing job file')
                else:
                    require(call(session, 'license')['allowed'] is True, 'License inconclusive')
                    reply = call(session, 'project/open', {'path': str(before[1])})
                    if completed_job(session, reply) != before:
                        raise CustomerFailure('reopen')
                call(session, 'session/close', {})
                require(app.wait(timeout=60) == 0, 'Unclean exit')
            finally:
                if app.poll() is None:
                    app.kill()


def probe():
    platform = os.environ['PLATFORM']
    current = json.loads(os.environ['PAIR'])['current']
    meta = current['assets']
    key = os.environ.pop('TAKEOFFPAL_BETA_KEY', '')
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if platform not in INSTALLERS:
            download(current['tag'], platform, meta, root)
            return
        path = download(current['tag'], ARCHIVE if platform == 'linux' else INSTALLERS[platform], meta, root)
        exercise(install(platform, path, meta), root, key)


if __name__ == '__main__':
    try:
        probe()
    except CustomerFailure as error:
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
            print('problem=' + str(error), file=out)
        sys.exit(1)
    except Exception as error:
        sys.exit(f'Inconclusive probe ({type(error).__name__})')
