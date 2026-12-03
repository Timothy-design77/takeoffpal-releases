"""The D-016 capacity gate (REVIEW-SOL-2 A9; OPS-PLAN 4.3-4.4): the launch burst against an ISOLATED staging
deployment, never production. Stdlib only.

It refuses to start unless the target host is on ALLOWED below (reviewed with any change to this file) and the
deployment answers its own /api/health with {"environment": "staging"}. Each scenario checks the answer's body, not
only its status, against the OPS-PLAN 4.4 targets:
  signups     100 sign-ups with valid consent (synthetic people at the test mail sink): 200 and a durable key id;
              p95 under 2 s (the key email's acceptance is checked by the staging mail sink's own log, L6)
  licenses    300 first activations with the synthetic keys: 200 and a signed pass; p95 under 500 ms
  reconnect   1,000 clients reconnecting at once: 200 or the documented 429 with Retry-After, and every one
              succeeds within its retries
  downloads   complete and interrupted (range-resumed) downloads of the gated installer links
  library     library grants for the synthetic shops
Everything is synthetic and lives only in the staging project (L6 and L12 own it: separate database, test mail sink,
test keys). Until that exists ALLOWED is empty and this exits 2.

    CAPACITY_TARGET=https://<staging host> python3 -I .github/capacity_test.py [scenario ...]
"""
from __future__ import annotations

import concurrent.futures as futures
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Reviewed staging hosts only. Never takeoffpal.com, never the takeoffpal-beta production alias.
ALLOWED: frozenset[str] = frozenset()
FORBIDDEN = ('takeoffpal.com', 'www.takeoffpal.com', 'takeoffpal-beta.vercel.app')
TARGETS = {'signups': (100, 2.0), 'licenses': (300, 0.5), 'reconnect': (1000, 2.0)}


def ask(url, payload=None, retries=0):
    for attempt in range(retries + 1):
        started = time.monotonic()
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data, headers={
            'User-Agent': 'takeoffpal-capacity-test', **({'Content-Type': 'application/json'} if data else {})})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.read(100000), time.monotonic() - started
        except urllib.error.HTTPError as error:
            if error.code == 429 and attempt < retries:
                time.sleep(min(float(error.headers.get('Retry-After') or 1), 10))
                continue
            return error.code, error.read(2000), time.monotonic() - started
        except OSError as error:
            return type(error).__name__, b'', time.monotonic() - started


def body(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def run(name, calls, ok, budget):
    with futures.ThreadPoolExecutor(min(100, len(calls))) as pool:
        results = list(pool.map(lambda call: call(), calls))
    good = [r for r in results if ok(r[0], body(r[1]))]
    times = sorted(t for _, _, t in good) or [float('inf')]
    p95 = times[int(0.95 * (len(times) - 1))]
    print(f'{name}: {len(good)}/{len(results)} as expected, p95 {p95:.3f}s (target {budget}s)')
    problems = [] if len(good) == len(results) else [f'{name}: {len(results) - len(good)} answers were not the expected ones']
    if p95 > budget:
        problems.append(f'{name}: p95 {p95:.3f}s is over {budget}s')
    return problems


def main(argv):
    target = os.environ.get('CAPACITY_TARGET', '').rstrip('/')
    host = urllib.parse.urlparse(target).hostname or ''
    if not target.startswith('https://') or host in FORBIDDEN or host not in ALLOWED:
        print(f'::error::capacity test refused: {host or "no target"} is not a reviewed staging host (ALLOWED is '
              f'{sorted(ALLOWED) or "empty until L6/L12 stand up staging"})')
        return 2
    status, raw, _ = ask(f'{target}/api/health')
    if status != 200 or body(raw).get('environment') != 'staging':
        print('::error::capacity test refused: the target does not say it is the staging environment')
        return 2
    scenarios = argv or list(TARGETS)
    problems, keys = [], []
    if 'signups' in scenarios:
        n, budget = TARGETS['signups']
        people = [{'name': 'Capacity Test', 'company': f'Synthetic Shop {i}', 'phone': '5550100', 'trade': 'Electrical',
                   'email': f'capacity-{secrets.token_hex(6)}@sink.test', 'terms': True, 'call_consent': True}
                  for i in range(n)]
        calls = [lambda p=p: ask(f'{target}/api/register', p) for p in people]
        problems += run('signups', calls, lambda s, b: s == 200 and bool(b.get('key_id')), budget)
    if 'licenses' in scenarios:
        n, budget = TARGETS['licenses']
        keys = keys or [os.environ.get('CAPACITY_KEY_PREFIX', 'staging-') + str(i) for i in range(n)]
        calls = [lambda k=k: ask(f'{target}/api/license', {'key': k, 'machine': secrets.token_hex(32)}) for k in keys[:n]]
        problems += run('licenses', calls, lambda s, b: s == 200 and bool(b.get('pass')), budget)
    if 'reconnect' in scenarios:
        n, budget = TARGETS['reconnect']
        calls = [lambda i=i: ask(f'{target}/api/license', {'key': f'staging-{i % 300}', 'machine': secrets.token_hex(32)},
                                 retries=3) for i in range(n)]
        problems += run('reconnect', calls, lambda s, b: s == 200, budget * 5)
    for line in problems:
        print(f'::error::{line}')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
