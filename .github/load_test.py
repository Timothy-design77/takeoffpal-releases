"""Load test of the customer endpoints at the D-016 burst, model-free, stdlib only.

D-016: 1,000 active users minimum; a launch-day burst of 100 sign-ups in an hour and 300 first installs in a day.
This sends, with CONCURRENCY requests in flight at once (default 20):
  * license checks: POST /api/license with a key that is not a real key, REQUESTS times (default 300: a day's first
    installs in about a minute). The server must refuse it (a 4xx), quickly, every time; a 5xx or a timeout fails.
  * the download and sign-up pages: GET /download and GET /register, REQUESTS times each.
  * the installers: HEAD each Latest installer link once (GitHub serves them; nothing is downloaded).
  * sign-ups: POST the sign-up form SIGNUPS times (default 100: the hour's burst, sent in a few minutes), ONLY to
    LOAD_TEST_SIGNUP_URL, a preview deployment, never production (a real sign-up keeps a record and sends email).
Fails when any request errors (5xx, timeout, connection) or the 95th-percentile time is over P95_SECONDS (default 2.5).

    python3 -I .github/load_test.py https://takeoffpal.com
"""
from __future__ import annotations

import concurrent.futures as futures
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

CONCURRENCY = int(os.environ.get('CONCURRENCY', '20'))
REQUESTS = int(os.environ.get('REQUESTS', '300'))
SIGNUPS = int(os.environ.get('SIGNUPS', '100'))
P95 = float(os.environ.get('P95_SECONDS', '2.5'))
LATEST = 'https://github.com/Timothy-design77/takeoffpal-releases/releases/latest/download/'
INSTALLERS = ('TakeoffPal-Setup.exe', 'TakeoffPal-Mac-arm64.dmg', 'TakeoffPal-Linux-x86_64.AppImage')


def ask(url: str, body: bytes | None = None, method: str | None = None, content: str = 'application/json'):
    started = time.monotonic()
    request = urllib.request.Request(url, data=body, method=method, headers={
        'User-Agent': 'takeoffpal-load-test', **({'Content-Type': content} if body else {})})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except OSError as error:
        status = type(error).__name__
    return status, time.monotonic() - started


def burst(name: str, calls, ok) -> list[str]:
    with futures.ThreadPoolExecutor(CONCURRENCY) as pool:
        results = list(pool.map(lambda call: call(), calls))
    times = sorted(seconds for _, seconds in results)
    bad = [status for status, _ in results if not ok(status)]
    p95 = times[int(0.95 * (len(times) - 1))] if times else 0.0
    statuses = {}
    for status, _ in results:
        statuses[status] = statuses.get(status, 0) + 1
    print(f'{name}: {len(results)} requests, {CONCURRENCY} at once, p95 {p95:.2f}s, max {times[-1]:.2f}s, '
          f'statuses {statuses}')
    problems = [f'{name}: {len(bad)} failed ({sorted(set(map(str, bad)))})'] if bad else []
    if p95 > P95:
        problems.append(f'{name}: p95 {p95:.2f}s is over {P95}s')
    return problems


def main(argv: list[str]) -> int:
    base = argv[0].rstrip('/')
    refused = lambda status: isinstance(status, int) and 400 <= status < 500
    page = lambda status: status == 200
    body = json.dumps({'key': 'load-test-not-a-real-key', 'machine': 'load-test'}).encode()
    problems = []
    problems += burst('license check (refused key)', [lambda: ask(f'{base}/api/license', body, 'POST')] * REQUESTS,
                      refused)
    problems += burst('/download', [lambda: ask(f'{base}/download')] * REQUESTS, page)
    problems += burst('/register', [lambda: ask(f'{base}/register')] * REQUESTS, page)
    problems += burst('Latest installers (HEAD)', [lambda name=name: ask(LATEST + name, method='HEAD')
                                                   for name in INSTALLERS], page)
    preview = os.environ.get('LOAD_TEST_SIGNUP_URL', '').rstrip('/')
    if preview and re.match(r'https://[^/]+\.vercel\.app$', preview):
        form = lambda n: ('name=Load+Test&company=Load+Test&phone=5550100&trade=Electrical&'
                          f'email=load-test-{n}%40example.com&health=load-test').encode()
        problems += burst('sign-up (preview)', [lambda n=n: ask(f'{preview}/api/register', form(n), 'POST',
                                                                 'application/x-www-form-urlencoded')
                                                 for n in range(SIGNUPS)], lambda s: isinstance(s, int) and s < 500)
    else:
        print('sign-up: skipped (set LOAD_TEST_SIGNUP_URL to a https://*.vercel.app preview; never production)')
    for problem in problems:
        print(f'::error::{problem}')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:] or ['https://takeoffpal.com']))
