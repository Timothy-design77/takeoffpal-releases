#!/usr/bin/env python3
"""Automatic front-end cut check for release candidates (Tim, Dec 18 2026: everything is an automation).

Run every 15 minutes by a systemd user timer on apartmentserver as tim. The cut-check-requests workflow lists draft
releases tagged vX.Y.Z without a report on the public cut-check-requests branch. For each request this script reads
the previous Latest's Estimator commit (its tag annotation, else its published Linux AppImage), runs cut_check.py
(Gemini 4 Neon xhigh as tim) and pushes branch cut-check/<tag> with only the two report files. The cut-check-report
workflow opens and merges the PR. No person is involved. Pushes use the apartmentserver GitHub SSH key.

  python3 -IB .github/cut_check_pipeline.py <releases clone> <estimator clone>
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

HERE = Path(__file__).resolve().parent
RELEASES = 'Timothy-design77/takeoffpal-releases'


def run(*args, cwd=None, check=True):
    return subprocess.run(list(args), cwd=cwd, check=check, capture_output=True, text=True).stdout.strip()


def previous_commit(releases):
    try:
        with urllib.request.urlopen(f'https://api.github.com/repos/{RELEASES}/releases/latest', timeout=60) as response:
            latest = json.load(response)
    except (OSError, ValueError):
        return ''
    tag = latest['tag_name']
    run('git', 'fetch', '-q', 'origin', f'+refs/tags/{tag}:refs/tags/{tag}', cwd=releases, check=False)
    if run('git', 'cat-file', '-t', f'refs/tags/{tag}', cwd=releases, check=False) == 'tag':
        found = re.search(r'^Estimator ([0-9a-f]{40})$',
                          run('git', 'cat-file', '-p', f'refs/tags/{tag}', cwd=releases), re.M)
        if found:
            return found.group(1)
    sys.path.insert(0, str(HERE))
    import check_cut_check
    return check_cut_check.previous_from_latest_installer()


def main(releases, estimator):
    releases, estimator = Path(releases), Path(estimator)
    run('git', 'fetch', '-q', 'origin', '+refs/heads/main:refs/remotes/origin/main',
        '+refs/heads/cut-check-requests:refs/remotes/origin/cut-check-requests', cwd=releases)
    requests = json.loads(run('git', 'show', 'origin/cut-check-requests:cut-check-requests.json', cwd=releases))
    previous = None
    for request in requests:
        tag, candidate = request['tag'], request.get('candidate_commit', '')
        if not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
            continue
        on_main = run('git', 'show', f'origin/main:cut-check/{tag}/cut-check.json', cwd=releases, check=False)
        if on_main and candidate in on_main:
            continue
        pushed = run('git', 'ls-remote', 'origin', f'refs/heads/cut-check/{tag}', cwd=releases)
        if pushed:
            run('git', 'fetch', '-q', 'origin', f'+refs/heads/cut-check/{tag}:refs/remotes/origin/cut-check/{tag}',
                cwd=releases)
            if run('git', 'show', f'origin/cut-check/{tag}:cut-check/{tag}/cut-check.json', cwd=releases,
                   check=False).find(candidate) >= 0:
                continue  # pushed already; the cut-check-report workflow opens and merges its PR
        if previous is None:
            previous = previous_commit(releases)
        if not previous:
            print(f'{tag}: previous Latest Estimator commit unresolved; Ship stays blocked')
            continue
        run('git', 'fetch', '-q', 'origin', '+refs/heads/*:refs/remotes/origin/*', cwd=estimator, check=False)
        run('git', 'checkout', '-q', '-f', '-B', f'cut-check/{tag}', 'origin/main', cwd=releases)
        run('git', 'rm', '-r', '-q', '--ignore-unmatch', f'cut-check/{tag}', cwd=releases)
        made = subprocess.run([sys.executable, '-IB', str(HERE / 'cut_check.py'), tag, str(estimator), candidate,
                               previous], cwd=releases)
        if made.returncode:
            print(f'{tag}: cut check failed; will retry on the next run')
            continue
        run('git', 'add', f'cut-check/{tag}/cut-check.json', f'cut-check/{tag}/cut-check.md', cwd=releases)
        run('git', '-c', 'user.name=Takeoff Pal cut check', '-c', 'user.email=cut-check@localhost',
            'commit', '-q', '-m', f'Cut-check report for {tag}', cwd=releases)
        # The report branch belongs to this automation; a regenerated report replaces the older one on it.
        run('git', 'push', '-q', f'--force-with-lease=refs/heads/cut-check/{tag}', 'origin',
            f'HEAD:refs/heads/cut-check/{tag}', cwd=releases)
        print(f'{tag}: pushed cut-check/{tag}')


if __name__ == '__main__':
    main(*sys.argv[1:3])
