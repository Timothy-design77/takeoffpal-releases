"""T-709 own-window proof on Linux: the AppImage, installed in ~/Applications and started as a double-click would (no
arguments) on an X display, shows its own Qt WebEngine window and starts no browser. Then, each launch again in its own
window (--session-file hands this driver the app's local API): the Beta Agreement first, the license gate, the key, the
built-in library, a job made from a plan and saved, the app quit and the job reopened, and uninstall keeping the job.
Usage: python3 linux.py <proof folder> <AppImage>; DISPLAY is set; TAKEOFFPAL_BETA_KEY unlocks it."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from proofkit import (KEY, OUT, api, check, consent_first, finish, job_state, library, locked_before_key, log, page_errors,
                      plan_pdf, readers, record_shot, redact, remember, remembered, session, sha256, shot_name,
                      uninstall, unlocked, wait)

BROWSER = re.compile(r'^(chrome|google-chrome|chromium|chromium-browse|firefox|firefox-bin|msedge|microsoft-edge|brave)')
XDG = Path(os.environ.get('XDG_DATA_HOME', ''))
DATA = (XDG if XDG.is_absolute() else Path.home() / '.local' / 'share') / 'Estimator'
PRIVATE = Path(tempfile.mkdtemp(prefix='takeoffpal-session-'))  # the session files: never in the proof folder


def run(*args):
    return subprocess.run(args, capture_output=True, text=True).stdout.strip()


def processes():
    rows = {}
    for line in run('ps', '-eo', 'pid=,comm=').splitlines():
        pid, _, comm = line.strip().partition(' ')
        rows[int(pid)] = comm.strip()
    return rows


class BrowserWatch(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.before = {pid for pid, comm in processes().items() if BROWSER.match(comm)}
        self.seen = {}

    def run(self):
        while True:
            for pid, comm in processes().items():
                if BROWSER.match(comm) and pid not in self.before:
                    self.seen.setdefault(pid, comm)
            time.sleep(0.5)


def shot(name, what):
    file = shot_name(name)
    subprocess.run(['scrot', '-o', '-q', '80', str(OUT / file)], check=False)
    record_shot(file, what)


def windows():
    rows = []
    for wid in run('xdotool', 'search', '--onlyvisible', '--name', 'Takeoff Pal').split():
        pid = run('xdotool', 'getwindowpid', wid)
        try:
            exe = os.path.realpath(f'/proc/{pid}/exe') if pid.isdigit() else ''
        except OSError:  # the process just ended
            exe = ''
        geometry = run('xdotool', 'getwindowgeometry', wid).replace('\n', ' ')
        rows.append({'wid': wid, 'pid': pid, 'exe': exe, 'name': run('xdotool', 'getwindowname', wid),
                     'geometry': geometry})
    return rows


def own_windows():
    return [w for w in windows() if re.search(r'appimage_extracted_|/\.mount_', w['exe'])]


def launch(app, watch, number, *args):
    """Start the installed AppImage; its own window must show and no browser start. With a session file: its API too."""
    file = PRIVATE / f'session-{number}.json' if number > 1 else None
    argv = [str(app), *(['--session-file', str(file)] if file else []), *args]
    child = subprocess.Popen(argv, stdout=open(OUT / f'app-output-{number}.txt', 'w'), stderr=subprocess.STDOUT,
                             env={**os.environ, 'APPIMAGE_EXTRACT_AND_RUN': '1'})
    own = wait(own_windows, 180, 1)
    time.sleep(15)  # the page draws
    log(f'launch {number}: windows {windows()}')
    shot(f'launch-{number}', f'launch {number}: the screen (X display)')
    check(f"launch {number}: its own window, owned by the app's process (the AppImage's Python)", own,
          '; '.join(f"'{w['name']}' pid {w['pid']} {w['exe']} {w['geometry']}" for w in own or windows()) or 'none')
    check(f'launch {number}: no browser started', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    s = session(file) if file else None
    if file and not check(f"launch {number}: the app's local session is ready", s is not None):
        stop(child, number)
        finish('Linux')
    return child, own, s


def stop(child, number):
    if child.poll() is None:
        child.terminate()
    try:
        child.wait(30)
    except subprocess.TimeoutExpired:
        child.kill()
    run('pkill', '-f', 'appimage_extracted_')
    wait(lambda: not own_windows(), 30, 1)
    output = OUT / f'app-output-{number}.txt'
    output.write_text(redact(output.read_text(errors='replace'))[-4000:])


def close(s, child, number):
    """Quit as the window's Quit does (session close): the app must exit, and with 0."""
    api(s, '/api/v1/session/close', {})
    try:
        code = child.wait(60)
    except subprocess.TimeoutExpired:
        code = None
    check(f'Application exits cleanly {number}', code == 0, f'exit {code}')
    stop(child, number)


def new_job(s, plan):
    """A job made from the plan as Choose plans makes one: created, then the plan added; its file saved."""
    status, _ = api(s, '/api/v1/project/create', {'name': plan.stem})
    info = api(s, '/api/v1/session')[1] or {}
    generation = info.get('generation')
    if generation is None:
        generation = (api(s, '/api/v1/project')[1] or {}).get('generation')
    query = urllib.parse.urlencode({'filename': plan.name, 'revision_id': 'rev-1', 'expected_generation': generation,
                                    'command_id': str(uuid.uuid4()), 'project_session_id': info.get('project_session_id')})
    added, _ = api(s, '/api/v1/source?' + query, data=plan.read_bytes(), kind='application/pdf')
    log(f'project/create HTTP {status}, source HTTP {added}')
    return job_state(s)


def main():
    check('the license key is given (TAKEOFFPAL_BETA_KEY)', bool(KEY))
    image = Path(sys.argv[2]).resolve()
    app = Path.home() / 'Applications' / image.name
    app.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(image, app)
    app.chmod(0o755)
    check('the AppImage installs in ~/Applications (the same bytes, executable)',
          sha256(app) == sha256(image) and os.access(app, os.X_OK), str(app))
    watch = BrowserWatch()
    watch.start()

    child, own, _ = launch(app, watch, 1)  # as a double-click starts it
    if own:
        tree = run('xwininfo', '-root', '-tree')
        (OUT / 'xwininfo.txt').write_text('\n'.join(line for line in tree.splitlines() if 'Takeoff Pal' in line) + '\n')
        subprocess.run(['xdotool', 'windowactivate', own[0]['wid']], capture_output=True)
        time.sleep(2)
        file = shot_name('window')
        subprocess.run(['scrot', '-o', '-u', '-q', '80', str(OUT / file)], check=False)
        record_shot(file, 'the Takeoff Pal window alone (its first screen, the Beta Agreement)')
    check('the app is still running', child.poll() is None, f'exit {child.poll()}')
    stop(child, 1)

    child, own, s = launch(app, watch, 2)  # the Beta Agreement, the gate, the key
    consent_first(s)
    api(s, '/api/v1/consent', {'choice': 'accepted', 'shown_text_sha256': '0' * 64})
    locked_before_key(s)
    shot('gate-before-key', 'agreed, no key yet: the license key screen in the window')
    gate = api(s, '/api/v1/license', {'key': KEY})[1] or {}
    check('The key opens TakeoffPal', gate.get('allowed') is True, f"allowed {gate.get('allowed')}, {gate.get('reason')}")
    close(s, child, 2)

    child, own, s = launch(app, watch, 3)  # unlocked: the library, a job from a plan, saved
    unlocked(s, 'The saved key opens TakeoffPal at the next launch')
    library(s)
    proof = sha256(image)
    remember(s, proof)
    job, documents, generation = before = new_job(s, plan_pdf(Path.home() / 'T709 plans' / 'Proof Plan.pdf'))
    check('Create and save a job from a plan', bool(job) and Path(job).exists() and len(documents) == 1,
          f'{job}; {len(documents)} plan(s); generation {generation}')
    readers(s)
    time.sleep(10)  # the window shows the new job
    shot('saved', 'the new job from Proof Plan.pdf, open in the window')
    close(s, child, 3)
    if not (job and Path(job).exists()):
        finish('Linux')

    child, own, s = launch(app, watch, 4, '--project', str(job))  # the saved job reopens
    after = job_state(s)
    check('Saved job and plan reopen after process restart', after == before, f'saved {before}, reopened {after}')
    remembered(s, proof)
    shot('reopened', 'the saved job reopened in the window')
    close(s, child, 4)

    page_errors(DATA)
    uninstall(app, job, sha256(job), DATA)
    check('no browser started at any point', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    finish('Linux')


if __name__ == '__main__':
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        check('the Linux proof ran to its end', False, traceback.format_exc()[-1500:])
        finish('Linux')
