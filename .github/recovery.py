"""Observe unchanged Ship. Roll back only the verified previous Latest from that Ship run."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_common import (FEED, INSTALLERS, RELEASES, SHA, annotation, api, digest, file_digest, issue, main,
                            mark, markers, output, published, require, run, summary, version)

PRIOR = 'ship/previous/'
CHECKED = 'ship/probed/'
RESTORED = 'ship/restored/'
SIGNALS = {'Customer download missing', 'Customer digest mismatch', 'Customer installation failed',
           'Customer startup failed', 'Customer saved job mismatch'}


def capture():
    """Called while Ship runs, outside its concurrency group. No draft or private access."""
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())['workflow_run']
    require(event['path'] == '.github/workflows/ship.yml' and event['event'] == 'workflow_dispatch'
            and event['head_branch'] == 'main' and event['head_repository']['full_name'] == RELEASES
            and SHA.fullmatch(event['head_sha']), 'Unexpected Ship event')
    prior = published(api('releases/latest'))
    context = PRIOR + f"{event['id']}/{event['run_attempt']}"
    # Never overwrite an earlier observation on a rerun of this listener.
    if not markers(event['head_sha'], context):
        mark(event['head_sha'], context, f"{prior['id']} {prior['tag']} {digest(prior)}")


def jobs(run_id, attempt):
    pages = api(f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100', '--paginate', '--slurp')
    return [job for page in pages for job in page['jobs']]


def previous(current, receipt):
    match = re.fullmatch(PRIOR + r'([0-9]+)/([0-9]+)', receipt['context'])
    require(match, 'Malformed Ship receipt')
    target_id, tag, fingerprint = receipt['description'].split()
    require(target_id.isdecimal() and version(tag) < version(current['tag']), 'Expected a strictly older Latest')
    target = published(api(f'releases/{target_id}'))
    require(target['id'] == int(target_id) and target['tag'] == tag and digest(target) == fingerprint,
            'Previous Latest differs from the observed release')
    return dict(current=current, previous=target, context=receipt['context'])


def discover():
    # Check actual publication even when Ship reported failure or lost its response.
    latest = api('releases/latest')
    current = published(latest)
    commit, message = annotation(current['tag'])
    expected = None
    if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_run':
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())['workflow_run']
        if event['conclusion'] == 'success':
            expected = PRIOR + f"{event['id']}/{event['run_attempt']}"
            require(message and commit == event['head_sha'] and latest['published_at'] >= event['run_started_at'],
                    'Ship reported success but Latest does not show this publication. Inspect the release.')
    if message is None:  # No new Ship, e.g. the old lightweight v5.2.0.
        return
    statuses = markers(commit, 'ship/')
    rid = str(current['id'])
    if any(s['context'] in (CHECKED + rid, RESTORED + rid) for s in statuses):
        return
    # The protected tag points at this Ship's main commit. Tie the snapshot to
    # the actual publish job, including its run attempt, never to version order.
    at = latest['published_at']
    for receipt in sorted(statuses, key=lambda s: s['created_at'], reverse=True):
        match = re.fullmatch(PRIOR + r'([0-9]+)/([0-9]+)', receipt['context'])
        if not match or receipt['created_at'] >= at or (expected and receipt['context'] != expected):
            continue
        publish = [j for j in jobs(*match.groups()) if j['name'] == 'publish' and j['head_sha'] == commit]
        if len(publish) != 1:
            continue
        job = publish[0]
        if (job['status'] == 'completed' and job['started_at'] and job['completed_at']
                and job['started_at'] <= at <= job['completed_at']):
            pair = previous(current, receipt)
            pair['commit'] = commit
            output('pair', pair)
            output('platforms', list(INSTALLERS) + [INSTALLERS['linux']] + sorted(FEED & current['assets'].keys()))
            summary(f"Observed Latest {current['tag']} after {pair['previous']['tag']}.")
            return
    require(not expected, 'No matching Ship observation. Check publication and the previous Latest immediately.')
    summary('No matching pre-publication Ship observation. Automatic rollback is disabled for this release.')


def reproduced(rows):
    failures = {'first': set(), 'second': set()}
    for job in rows:
        which, _, platform = job['name'].partition(' ')
        if (which not in failures or platform not in set(INSTALLERS) | FEED | {INSTALLERS['linux']}
                or job['status'] != 'completed' or job['conclusion'] != 'failure'):
            continue
        steps = {s['name']: s['conclusion'] for s in job['steps'] if s['status'] == 'completed'}
        if steps.get('Probe public Latest') != 'failure':
            continue
        for signal in SIGNALS:
            if steps.get(signal) == 'success':
                failures[which].add((platform, signal))
    common = failures['first'] & failures['second']
    return ', '.join(f'{platform} — {signal}' for platform, signal in sorted(common))


def classify():
    pair = json.loads(os.environ['PAIR'])
    if os.environ['RESULT'] == 'success':
        mark(pair['commit'], CHECKED + str(pair['current']['id']), 'Both public checks passed')
        return
    reason = reproduced(jobs(os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_RUN_ATTEMPT']))
    require(reason, 'No matching completed customer failure on two fresh runners. Latest unchanged.')
    output('confirmed', True)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        print('reason=' + reason, file=out)


def verify_downloads(target, restored=False):
    """Independently rehash the entire public predecessor, then its actual Latest links."""
    with tempfile.TemporaryDirectory() as temp:
        for name, info in target['assets'].items():
            direct = f"https://github.com/{RELEASES}/releases/download/{target['tag']}/{name}"
            url = direct
            if restored:
                url = f'https://github.com/{RELEASES}/releases/latest/download/{name}'
                location = run('curl', '-fsSI', '-o', os.devnull, '-w', '%{redirect_url}', url)
                require(location.decode() == direct, 'Latest link points at another release')
            dest = Path(temp) / name
            code = run('curl', '-fsSL', '--retry', '2', '--max-time', '240', '-o', str(dest), '-w', '%{http_code}', url)
            require(code == b'200' and file_digest(dest) == info['sha256'] and dest.stat().st_size == info['bytes'],
                    'Public rollback asset SHA-256 or size mismatch')
            if name.endswith('.sha256'):
                side = dest.read_bytes().split()
                require(side and side[0] == target['assets'][name[:-7]]['sha256'].encode(), 'Sidecar mismatch')


def restore():
    pair = json.loads(os.environ['PAIR'])
    commit = pair['commit']
    old, target = pair['current'], pair['previous']
    require(os.environ['REASON'].strip(), 'Missing confirmation')
    receipt, = [s for s in markers(commit, PRIOR) if s['context'] == pair['context']]
    require(dict(previous(old, receipt), commit=commit) == pair, 'Changed rollback target')
    context = RESTORED + str(old['id'])
    require(not markers(commit, context), 'Already rolled back this release')
    verify_downloads(target)
    require(published(api('releases/latest')) == old, 'Latest changed during rollback verification')
    result = api(f"releases/{target['id']}", '-X', 'PATCH', '-f', 'make_latest=true')
    require(published(result) == target and published(api('releases/latest')) == target,
            'Rollback API result or Latest mismatch')
    verify_downloads(target, restored=True)
    require(published(api('releases/latest')) == target, 'Latest changed during link verification')
    mark(commit, context, f"Restored {target['tag']} after {old['tag']}")


def report():
    pair = json.loads(os.environ['PAIR'])
    failed, target = pair['current']['tag'], pair['previous']['tag']
    result = (f'Restored {target} as Latest after {failed} failed.' if os.environ['SWITCH'] == 'success' else
              f'Could not verify automatic rollback from {failed} to {target}. Check Latest immediately.')
    link = f"https://github.com/{RELEASES}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    detail = 'Reproduced on two runners — ' + os.environ['REASON']
    issue('Takeoff Pal rollback — ' + failed, f'{result}\n\n{detail}\n\n[Recovery run]({link})')
    summary(result)


if __name__ == '__main__':
    sys.exit(main(dict(capture=capture, discover=discover, classify=classify, restore=restore, report=report)))
