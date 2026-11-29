"""Weekly SMOKE test of the customer endpoints (not a capacity test: see capacity_test.py). Read-only, stdlib only.

Each probe must give its exact expected answer, so a server that refuses everything (all 429s or 500s) fails:
  * license: POST /api/license with a well-formed machine id and a key of the issued shape that was never issued must
    answer exactly 401 {"status": "bad_key"}: the database lookup ran (never Stripe) and refused it;
  * /download and /register answer 200 and hold their expected markers;
  * the three Latest installers answer HEAD with 200 (GitHub serves them; nothing is downloaded).
A few requests in flight (CONCURRENCY, default 5) and REQUESTS per probe (default 10): about 60 calls a week.

    python3 -I .github/site_smoke.py https://takeoffpal.com
"""
from __future__ import annotations

import concurrent.futures as futures
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

CONCURRENCY = int(os.environ.get('CONCURRENCY', '5'))
REQUESTS = int(os.environ.get('REQUESTS', '10'))
P95 = float(os.environ.get('P95_SECONDS', '2.5'))
LATEST = 'https://github.com/Timothy-design77/takeoffpal-releases/releases/latest/download/'
INSTALLERS = ('TakeoffPal-Setup.exe', 'TakeoffPal-Mac-arm64.dmg', 'TakeoffPal-Linux-x86_64.AppImage')


def ask(url, body=None, method=None):
    started = time.monotonic()
    request = urllib.request.Request(url, data=body, method=method, headers={
        'User-Agent': 'takeoffpal-site-smoke', **({'Content-Type': 'application/json'} if body else {})})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read(200000).decode('utf-8', 'replace'), time.monotonic() - started
    except urllib.error.HTTPError as error:
        return error.code, error.read(2000).decode('utf-8', 'replace'), time.monotonic() - started
    except OSError as error:
        return type(error).__name__, '', time.monotonic() - started


def probe(name, calls, expect):
    with futures.ThreadPoolExecutor(CONCURRENCY) as pool:
        results = list(pool.map(lambda call: call(), calls))
    bad = [(status, body[:80]) for status, body, _ in results if not expect(status, body)]
    times = sorted(t for _, _, t in results)
    p95 = times[int(0.95 * (len(times) - 1))]
    print(f'{name}: {len(results)} requests, p95 {p95:.2f}s, {len(bad)} unexpected')
    problems = [f'{name}: {len(bad)} unexpected answers, e.g. {bad[0]}'] if bad else []
    if p95 > P95:
        problems.append(f'{name}: p95 {p95:.2f}s is over {P95}s')
    return problems


def refused(status, body):
    try:
        return status == 401 and json.loads(body).get('status') == 'bad_key'
    except ValueError:
        return False


def main(argv):
    base = argv[0].rstrip('/')
    license_body = lambda: json.dumps({'key': 'cus_beta' + secrets.token_hex(20), 'machine': secrets.token_hex(32)}).encode()
    problems = []
    problems += probe('license (unissued key)', [lambda: ask(f'{base}/api/license', license_body(), 'POST')] * REQUESTS, refused)
    problems += probe('/download', [lambda: ask(f'{base}/download')] * REQUESTS,
                      lambda s, b: s == 200 and 'TakeoffPal-Setup.exe' in b)
    problems += probe('/register', [lambda: ask(f'{base}/register')] * REQUESTS,
                      lambda s, b: s == 200 and 'action="/api/register"' in b)
    problems += probe('Latest installers (HEAD)', [lambda n=n: ask(LATEST + n, method='HEAD') for n in INSTALLERS],
                      lambda s, b: s == 200)
    for line in problems:
        print(f'::error::{line}')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:] or ['https://takeoffpal.com']))
