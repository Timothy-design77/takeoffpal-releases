"""T-709 own-window proof on Linux: the AppImage, started as a double-click would (no arguments) on an X display, shows
its own Qt WebEngine window and starts no browser. Usage: python3 linux.py <proof folder> <AppImage>; DISPLAY is set."""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from proofkit import check, finish, log, record_shot, shot_name, OUT, wait

BROWSER = re.compile(r'^(chrome|google-chrome|chromium|chromium-browse|firefox|firefox-bin|msedge|microsoft-edge|brave)')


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
        exe = os.path.realpath(f'/proc/{pid}/exe') if pid.isdigit() else ''
        geometry = run('xdotool', 'getwindowgeometry', wid).replace('\n', ' ')
        rows.append({'wid': wid, 'pid': pid, 'exe': exe, 'name': run('xdotool', 'getwindowname', wid),
                     'geometry': geometry})
    return rows


def main():
    image = Path(sys.argv[2]).resolve()
    app = Path.home() / 'Applications' / image.name
    app.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(image, app)
    app.chmod(0o755)
    watch = BrowserWatch()
    watch.start()
    child = subprocess.Popen([str(app)], stdout=open(OUT / 'app-output.txt', 'w'), stderr=subprocess.STDOUT,
                             env={**os.environ, 'APPIMAGE_EXTRACT_AND_RUN': '1'})
    own = wait(lambda: [w for w in windows() if re.search(r'appimage_extracted_|/\.mount_', w['exe'])], 180, 1)
    time.sleep(15)  # the page draws
    log(f"windows: {windows()}")
    shot('launch', 'the AppImage started with no arguments: the screen (X display)')
    check("its own window, owned by the app's process (the AppImage's Python)", own,
          '; '.join(f"'{w['name']}' pid {w['pid']} {w['exe']} {w['geometry']}" for w in own or windows()) or 'none')
    if own:
        tree = run('xwininfo', '-root', '-tree')
        (OUT / 'xwininfo.txt').write_text('\n'.join(line for line in tree.splitlines() if 'Takeoff Pal' in line) + '\n')
        subprocess.run(['xdotool', 'windowactivate', own[0]['wid']], capture_output=True)
        time.sleep(2)
        file = shot_name('window')
        subprocess.run(['scrot', '-o', '-u', '-q', '80', str(OUT / file)], check=False)
        record_shot(file, 'the Takeoff Pal window alone (its first screen, the Beta Agreement)')
    check('no browser started', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    check('the app is still running', child.poll() is None, f'exit {child.poll()}')
    output = (OUT / 'app-output.txt').read_text(errors='replace')
    (OUT / 'app-output.txt').write_text(re.sub(r'(session|attempt)=[^&\s"\']+', r'\1=[redacted]', output)[-4000:])
    child.terminate()
    run('pkill', '-f', 'appimage_extracted_')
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
