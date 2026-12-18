#!/usr/bin/env python3
"""Automatic front-end cut check for release candidates (Tim, Dec 18 2026: everything is an automation).

Run every 15 minutes by the systemd user timer takeoffpal-cut-check.timer on apartmentserver as tim. The
cut-check-requests workflow lists, on the public cut-check-requests branch, each draft release tagged vX.Y.Z whose
report is missing or out of date: {tag, candidate_commit, previous_commit}. For each request this script runs
cut_check.py (Gemini 4 Neon xhigh as tim) and pushes branch cut-check/<tag>-<candidate8>-<previous8> with only the two
report files. The cut-check-report workflow opens and merges the PR. No person is involved, and nothing is force-pushed.
Pushes use the apartmentserver GitHub SSH key.

  python3 -IB .github/cut_check_pipeline.py <releases clone> <estimator clone>
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SHA = re.compile('[0-9a-f]{40}')
ENV = dict(os.environ, GIT_TERMINAL_PROMPT='0', GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=30')


def git(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, env=ENV, capture_output=True, text=True, timeout=600)


def report_matches(text, candidate, previous):
    try:
        report = json.loads(text)
    except ValueError:
        return False
    return report.get('candidate_commit') == candidate and report.get('previous_commit') == previous


def main(releases, estimator):
    releases, estimator = Path(releases), Path(estimator)
    git('fetch', '-q', '--prune', 'origin', '+refs/heads/main:refs/remotes/origin/main',
        '+refs/heads/cut-check-requests:refs/remotes/origin/cut-check-requests', cwd=releases)
    shown = git('show', 'origin/cut-check-requests:cut-check-requests.json', cwd=releases)
    if shown.returncode:
        print('no cut-check-requests branch yet')
        return
    for request in json.loads(shown.stdout):
        tag = request.get('tag', '')
        candidate, previous = request.get('candidate_commit', ''), request.get('previous_commit', '')
        if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
            continue
        if not (SHA.fullmatch(candidate or '') and SHA.fullmatch(previous or '')) or candidate == previous:
            print(f'{tag}: candidate or previous Latest Estimator commit unresolved; Ship stays blocked')
            continue
        on_main = git('show', f'origin/main:cut-check/{tag}/cut-check.json', cwd=releases)
        if on_main.returncode == 0 and report_matches(on_main.stdout, candidate, previous):
            continue
        branch = f'cut-check/{tag}-{candidate[:8]}-{previous[:8]}'
        if git('ls-remote', '--exit-code', 'origin', f'refs/heads/{branch}', cwd=releases).returncode == 0:
            continue  # pushed already; the cut-check-report workflow opens and merges its PR
        git('fetch', '-q', 'origin', '+refs/heads/*:refs/remotes/origin/*', cwd=estimator)
        git('checkout', '-q', '-f', '--detach', 'origin/main', cwd=releases)
        git('rm', '-r', '-q', '--ignore-unmatch', f'cut-check/{tag}', cwd=releases)
        made = subprocess.run([sys.executable, '-IB', str(HERE / 'cut_check.py'), tag, str(estimator), candidate,
                               previous], cwd=releases, env=ENV, timeout=1800)
        if made.returncode:
            print(f'{tag}: cut check failed; will retry on the next run')
            continue
        git('add', f'cut-check/{tag}/cut-check.json', f'cut-check/{tag}/cut-check.md', cwd=releases)
        git('-c', 'user.name=Takeoff Pal cut check', '-c', 'user.email=cut-check@localhost',
            'commit', '-q', '-m', f'Cut-check report for {tag}', cwd=releases)
        pushed = git('push', '-q', 'origin', f'HEAD:refs/heads/{branch}', cwd=releases)
        print(f'{tag}: pushed {branch}' if pushed.returncode == 0 else f'{tag}: push failed; will retry')


if __name__ == '__main__':
    main(*sys.argv[1:3])
