"""Own-window proof (T-709, Ship): the checks, screenshots and README every OS driver shares. Never writes the key or a session."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

OUT = Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True, exist_ok=True)
KEY = os.environ.get('TAKEOFFPAL_BETA_KEY', '')
results, shots = [], []


def redact(text):
    text = re.sub(r'(session|attempt)=[^&\s"\'<>]+', r'\1=[redacted]', str(text))
    text = re.sub(r'[​-‏⁠﻿]+', '', text)  # a page title's invisible marks
    return text.replace(KEY, '***') if KEY else text


def log(line):
    line = redact(line)
    print(line, flush=True)
    with open(OUT / 'driver.log', 'a', encoding='utf-8') as stream:
        stream.write(line + '\n')


def check(name, ok, detail=''):
    results.append((bool(ok), name, redact(detail)))
    log(f"{'PASS' if ok else 'FAIL'} {name}{'  ' + str(detail) if detail else ''}")
    return bool(ok)


def shot_name(name):
    return f'{len(shots) + 1:03d}-{re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:60]}.jpg'


def record_shot(file, what):
    shots.append((file, redact(what)))
    log(f'screenshot {file}: {what}')


def processes():
    """{pid: command} of every process (ps -A works the same on macOS and Linux)."""
    rows = {}
    for line in subprocess.run(['ps', '-Ao', 'pid=,comm='], capture_output=True, text=True).stdout.splitlines():
        pid, _, comm = line.strip().partition(' ')
        rows[int(pid)] = comm.strip()
    return rows


class BrowserWatch(threading.Thread):
    """Every browser process that starts while the proof runs (is_browser: a command that is a browser)."""
    def __init__(self, is_browser):
        super().__init__(daemon=True)
        self.is_browser = is_browser
        self.before = {pid for pid, comm in processes().items() if is_browser(comm)}
        self.seen = {}

    def run(self):
        while True:
            for pid, comm in processes().items():
                if self.is_browser(comm) and pid not in self.before:
                    self.seen.setdefault(pid, comm)
            time.sleep(0.5)


def plan_pdf(path):
    """A 3-page mixed-trade plan (A1.1, E1.1, M1.1) so hosted preflight checks multi-trade PDF import."""
    pages = [
        ('0.5 w 36 36 1152 720 re S 120 140 960 500 re S '
         'BT /F1 22 Tf 60 720 Td (A1.1 ARCHITECTURAL FLOOR PLAN - made-up data) Tj ET'),
        ('0.5 w 36 36 1152 720 re S 200 200 m 900 200 l 900 600 l 200 600 l h S '
         'BT /F1 22 Tf 60 720 Td (E1.1 ELECTRICAL POWER PLAN - made-up data) Tj ET'),
        ('0.5 w 36 36 1152 720 re S 180 180 840 440 re S '
         'BT /F1 22 Tf 60 720 Td (M1.1 MECHANICAL PLAN - made-up data) Tj ET'),
    ]
    page_ids = [4 + i * 2 for i in range(len(pages))]
    objects = [
        '<< /Type /Catalog /Pages 2 0 R >>',
        f'<< /Type /Pages /Kids [{" ".join(f"{pid} 0 R" for pid in page_ids)}] /Count {len(pages)} >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ]
    for i, content in enumerate(pages):
        cid = 5 + i * 2
        objects.append(
            f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1224 792] '
            f'/Resources << /Font << /F1 3 0 R >> >> /Contents {cid} 0 R >>'
        )
        objects.append(f'<< /Length {len(content)} >>\nstream\n{content}\nendstream')
    body, offsets = '%PDF-1.4\n', []
    for index, item in enumerate(objects):
        offsets.append(len(body))
        body += f'{index + 1} 0 obj\n{item}\nendobj\n'
    xref = len(body)
    body += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n' + ''.join(f'{o:010d} 00000 n \n' for o in offsets)
    body += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(body.encode('latin-1'))
    return Path(path)


def wait(until, seconds, step=0.5):
    end = time.monotonic() + seconds
    while True:
        value = until()
        if value or time.monotonic() > end:
            return value
        time.sleep(step)


# --- the app's local API: Ship's install checks from before the own window, asked of the app in its own window -----------
# --session-file makes the app write its origin and session token to a private file (never in OUT); its window still opens.
PROOF_PREF = 'estimator.betaProof'


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def api(s, route, body=None, data=None, kind='application/json'):
    """One call as the app's page makes it: (HTTP status, JSON reply or None); status 0 when nothing answers."""
    if body is not None:
        data = json.dumps(body).encode()
    request = urllib.request.Request(s['origin'] + route, data=data, method='GET' if data is None else 'POST',
                                     headers={'Origin': s['origin'], 'X-Estimator-Session': s['token'],
                                              'Content-Type': kind})
    try:
        with urllib.request.urlopen(request, timeout=120) as reply:
            return reply.status, json.loads(reply.read() or b'null')
    except urllib.error.HTTPError as failure:
        return failure.code, None
    except (OSError, ValueError):
        return 0, None


def session(file, seconds=150):
    """The running app's origin and token, once its startup is ready; None if it never is."""
    if not wait(lambda: file.exists() and file.stat().st_size > 0, seconds, 0.5):
        return None
    time.sleep(0.5)
    s = json.loads(file.read_text(encoding='utf-8'))
    return s if wait(lambda: (api(s, '/api/v1/startup')[1] or {}).get('status') == 'ready', 120, 0.5) else None


def consent_first(s):
    accepted = (api(s, '/api/v1/consent')[1] or {}).get('accepted')
    check('The Beta Agreement comes first, the license waits for it',
          accepted is False and api(s, '/api/v1/license')[0] != 200, f'accepted {accepted}')


def locked_before_key(s):
    gate = api(s, '/api/v1/license')[1] or {}
    check('Locked before a key (no_key)', gate.get('allowed') is False and gate.get('reason') == 'no_key',
          f"allowed {gate.get('allowed')}, {gate.get('reason')}")
    check('The gate holds: library answers 402', api(s, '/api/v1/library/items')[0] == 402)


def unlocked(s, name):
    gate = api(s, '/api/v1/license')[1] or {}
    check(name, gate.get('allowed') is True, f"allowed {gate.get('allowed')}, {gate.get('reason')}")


def library(s):
    items = api(s, '/api/v1/library/items')[1] or {}
    note = ((api(s, '/api/v1/session')[1] or {}).get('catalog_source') or {}).get('licence_note') or ''
    count = len(items.get('items') or [])
    check('Built-in library connected on a fresh start',
          count == 1903 and note == items.get('licence_note') and '© 2026 TakeoffPal' in note, f'{count} items; {note}')


def readers(s):
    runtime = (api(s, '/api/v1/readers')[1] or {}).get('runtime') or {}
    check('Bundled native reader is available', runtime.get('available') is True, json.dumps(runtime)[:300])


def remember(s, value):
    status, _ = api(s, '/api/v1/ui-prefs', {'values': {PROOF_PREF: value}})
    check('A native preference saves', status == 200, f'HTTP {status}')


def remembered(s, value):
    values = (api(s, '/api/v1/ui-prefs')[1] or {}).get('values') or {}
    check('Native preferences survive process restart', values.get(PROOF_PREF) == value, str(values.get(PROOF_PREF)))


def job_state(s):
    """The open job: its file, its plans' document ids and its generation, once no processing runs."""
    wait(lambda: not (api(s, '/api/v1/session')[1] or {}).get('processing_run_id'), 120, 1)
    info, project = api(s, '/api/v1/session')[1] or {}, api(s, '/api/v1/project')[1] or {}
    path = info.get('project_path')
    documents = [d.get('document_id') for d in (project.get('records') or {}).get('source_document') or []]
    return (str(Path(path).resolve()) if path else None), documents, project.get('generation')


def page_errors(data):
    """The page's own errors (window.onerror, unhandled rejections) go to the app's log as frontend_error."""
    logs = Path(data) / 'logs'
    lines = [line for file in sorted(logs.glob('estimator.log*'))
             for line in file.read_text(encoding='utf-8', errors='replace').splitlines() if 'frontend_error' in line]
    check('No page errors (no frontend_error in the app log)', logs.is_dir() and not lines,
          ' | '.join(lines)[:600] if lines else f'{logs} {"read" if logs.is_dir() else "missing"}')


def uninstall(installed, job, saved, data):
    """Removing the app keeps the estimator's job (same bytes) and settings."""
    installed = Path(installed)
    if installed.is_dir():
        shutil.rmtree(installed, ignore_errors=True)
    else:
        installed.unlink(missing_ok=True)
    check('Uninstall removes this installation', not installed.exists())
    check('Uninstall preserves the saved job', bool(job) and Path(job).exists() and sha256(job) == saved, str(job))
    check('Uninstall preserves native preferences', (Path(data) / 'settings' / 'ui-prefs.json').exists())


def finish(platform):
    run = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/" \
          f"{os.environ.get('GITHUB_RUN_ID', '')}"
    failed = [r for r in results if not r[0]]
    lines = [f'# Own-window proof: {platform}', '',
             f'- Run: {run}', f"- Build tag: {os.environ.get('TAG', '?')}",
             f"- Result: {'FAIL' if failed else 'PASS'} ({len(results) - len(failed)} of {len(results)} checks passed)", '',
             '## Checks', '', '| Result | Check | Detail |', '|---|---|---|']
    lines += [f"| {'PASS' if ok else 'FAIL'} | {name} | {detail.replace('|', '/')[:300]} |" for ok, name, detail in results]
    lines += ['', '## Screenshots', '', '| File | What it shows (the step it proves) |', '|---|---|']
    lines += [f'| {file} | {what} |' for file, what in shots]
    (OUT / 'README.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    log(f"{'FAIL' if failed else 'PASS'}: {len(results) - len(failed)} of {len(results)} checks passed")
    sys.exit(1 if failed or not results else 0)
