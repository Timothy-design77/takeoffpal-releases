"""T-709 own-window proof: the checks, screenshots and README every OS driver shares. Never writes the key or a session."""
import os
import re
import sys
import time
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


def plan_pdf(path):
    """A one-page made-up plan (a title block and four room walls), for Choose plans."""
    content = ('0.5 w 36 36 1152 720 re S 200 200 m 900 200 l 900 600 l 200 600 l h S '
               'BT /F1 24 Tf 60 60 Td (T-709 PROOF PLAN - made-up data) Tj ET')
    objects = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1224 792] /Resources << /Font << /F1 5 0 R >> >> '
               '/Contents 4 0 R >>',
               f'<< /Length {len(content)} >>\nstream\n{content}\nendstream',
               '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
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


def finish(platform):
    run = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/" \
          f"{os.environ.get('GITHUB_RUN_ID', '')}"
    failed = [r for r in results if not r[0]]
    lines = [f'# T-709 own-window proof: {platform}', '',
             f'- Run: {run}', f"- Build tag: {os.environ.get('TAG', '?')}",
             f"- Estimator commit: {os.environ.get('ESTIMATOR_COMMIT', '?')}",
             f"- Result: {'FAIL' if failed else 'PASS'} ({len(results) - len(failed)} of {len(results)} checks passed)", '',
             '## Checks', '', '| Result | Check | Detail |', '|---|---|---|']
    lines += [f"| {'PASS' if ok else 'FAIL'} | {name} | {detail.replace('|', '/')[:300]} |" for ok, name, detail in results]
    lines += ['', '## Screenshots', '', '| File | What it shows (the step it proves) |', '|---|---|']
    lines += [f'| {file} | {what} |' for file, what in shots]
    (OUT / 'README.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    log(f"{'FAIL' if failed else 'PASS'}: {len(results) - len(failed)} of {len(results)} checks passed")
    sys.exit(1 if failed or not results else 0)
