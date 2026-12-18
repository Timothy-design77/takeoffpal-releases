"""Recover only automatic Ship publications, using the predecessor sealed in the protected tag."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_common import (BOT, Blocked, FEED, INSTALLERS, RELEASES, annotation, api, assets, digest, file_digest, jobs,
                            latest_link, main, mark, markers, notice, output, published, published_identity, require,
                            run, summary, version, workflow_run)

INCONCLUSIVE = 'ship/inconclusive/'
CHECKED = 'ship/probed/'
RESTORED = 'ship/restored/'
SIGNALS = {'Customer download missing', 'Customer digest mismatch', 'Customer installation failed',
           'Customer project create failed', 'Customer project open failed', 'Customer startup failed',
           'Customer saved job mismatch'} | {f'Customer project {op} failed ({code})'
                                            for op in ('create', 'open') for code in (409, 503)}


def publish_jobs(latest, commit, row):
    if row['event'] != 'workflow_dispatch' or row['head_sha'] != commit:
        return []
    return [j for j in jobs(row['id'], row['run_attempt'])
            if j['name'] == 'publish' and j['head_sha'] == commit and j['status'] == 'completed'
            and j['started_at'] and j['completed_at'] and j['started_at'] <= latest['published_at'] <= j['completed_at']]


def manual_approval(latest, commit, target):
    path = f'actions/workflows/ship.yml/runs?branch=main&head_sha={commit}&status=success&per_page=100'
    rows = api(path)
    matches = [job for row in rows['workflow_runs'] if row['actor']['login'] != BOT and row['conclusion'] == 'success'
               for job in publish_jobs(latest, commit, row) if job['conclusion'] == 'success']
    if len(matches) != 1 or rows.get('total_count', 0) > len(rows['workflow_runs']):
        return False
    # Manual gh release edit prints the published URL. Resolve its unique, immutable
    # tag to the actual release ID and complete asset fingerprint. Never echo logs.
    raw = run('gh', 'api', f"repos/{RELEASES}/actions/jobs/{matches[0]['id']}/logs")
    urls = re.findall(rb'(?m)^[0-9T:.-]+Z +(https://github\.com/[^\r\n ]+/releases/tag/[^\r\n ]+)\r?$', raw)
    tag = target['tag']
    return (urls == [f'https://github.com/{RELEASES}/releases/tag/{tag}'.encode()]
            and published(api('releases/tags/' + tag)) == target)


def approved(latest):
    """Manual Ship is its own approval. Auto Ship must also have passed public probes."""
    target = published(latest)
    commit, message = annotation(target['tag'])
    if not message or re.fullmatch(r'Estimator [0-9a-f]{40}\s*', message):
        return manual_approval(latest, commit, target)
    record = receipt(message)
    if not record or record[2:4] != (str(target['id']), digest(target)):
        return False
    context = CHECKED + str(target['id'])
    for status in markers(commit, context):
        if status['context'] != context:
            continue
        match = re.fullmatch(r'([0-9]+)/([0-9]+)', status['description'])
        if not match:
            continue
        row = workflow_run('recovery', *match.groups())
        if row['conclusion'] == 'success' and any(
                j['name'] == 'Verify ' + digest(target) and j['conclusion'] == 'success'
                for j in jobs(*match.groups())):
            return True
    return False


def ready(latest):
    require(os.environ.get('PROBE_CONFIGURED', '').lower() == 'true', 'Recovery probe credential is unavailable')
    require(api('actions/workflows/recovery.yml')['state'] == 'active', 'Recovery workflow is not active')
    require(approved(latest), 'Latest has no verified Ship approval. Wait for public verification or inspect recovery.')


def receipt(message):
    # Only automatic Ship adds this second line, before pushing its protected tag.
    if not message or '\nAuto Ship ' not in message:
        return None
    match = re.fullmatch(r'Estimator [0-9a-f]{40}\nAuto Ship (\d+)/(\d+) (\d+) ([0-9a-f]{64}) (\d+) ([0-9a-f]{64})\s*',
                         message)
    require(match, 'Invalid automatic Ship tag')
    return match.groups()


def observed(latest):
    current = published_identity(latest)
    try:
        current['assets'] = assets(latest)
    except Blocked:
        # Never send unexpected names to the runner matrix. Pin the malformed
        # set for the pre-restore comparison without treating it as executable.
        # Download counts may change even on an immutable release.
        invalid = sorted(digest([a.get(k) for k in ('name', 'state', 'size', 'digest')]) for a in latest['assets'])
        current.update(assets={}, invalid=digest(invalid))
    return current


def publication(latest, commit, record):
    run_id, attempt, rid, expected, prior, fingerprint = record
    current = published_identity(latest)
    row = workflow_run('ship', run_id, attempt)
    require(str(current['id']) == rid and row['actor']['login'] == BOT and len(publish_jobs(latest, commit, row)) == 1,
            'Latest does not match the automatic Ship publish job')
    previous = api('releases/' + prior)
    target = published(previous)
    require(str(target['id']) == prior and digest(target) == fingerprint and version(target['tag']) < version(current['tag'])
            and approved(previous), 'Cannot prove the approved predecessor. Inspect Latest immediately.')
    current = observed(latest)
    return dict(commit=commit, current=current, previous=target, expected=expected, matched=digest(current) == expected)


def discover():
    event = None
    if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_run':
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())['workflow_run']
        if event['actor']['login'] != BOT:
            return
    latest = api('releases/latest')
    commit, message = annotation(latest['tag_name'])
    record = receipt(message)
    if event and (not record or record[:2] != (str(event['id']), str(event['run_attempt']))):
        require(event['conclusion'] != 'success', 'Ship succeeded but Latest does not match. Inspect the publication.')
        return
    if not record:
        return  # manual, including scheduled discovery
    rid = str(latest['id'])
    statuses = markers(commit, 'ship/')
    contexts = {s['context'] for s in statuses}
    if RESTORED + rid in contexts or (CHECKED + rid in contexts and approved(latest)):
        return
    failures = {s['target_url'] for s in statuses if s['context'] == INCONCLUSIVE + rid}
    if len(failures) >= 2 and os.environ.get('GITHUB_EVENT_NAME') == 'schedule':
        summary('Automatic verification paused after two inconclusive runs. Inspect and re-run recovery manually.')
        return
    pair = publication(latest, commit, record)
    current = pair['current']
    output('pair', pair)
    output('platforms', list(INSTALLERS) + [INSTALLERS['linux']] + sorted(FEED & current['assets'].keys()))
    summary(f"Checking {current['tag']} against approved predecessor {pair['previous']['tag']}.")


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
    rid = str(pair['current']['id'])
    if digest(pair['current']) != pair['expected']:
        reason = 'Published files differ from the automatic Ship approval'
    elif os.environ['RESULT'] == 'success':
        mark(pair['commit'], CHECKED + rid, f"{os.environ['GITHUB_RUN_ID']}/{os.environ['GITHUB_RUN_ATTEMPT']}")
        return
    else:
        reason = reproduced(jobs(os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_RUN_ATTEMPT']))
        if not reason:
            mark(pair['commit'], INCONCLUSIVE + rid, 'Inconclusive public probes')
            notice('Recovery inconclusive for ' + pair['current']['tag'],
                   'Latest unchanged. Inspect the failed checks. Scheduled retries stop after two inconclusive runs.')
    output('confirmed', True)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        print('reason=' + reason, file=out)


def verify_downloads(target, restored=False):
    """Independently rehash the entire public predecessor, then its actual Latest links."""
    with tempfile.TemporaryDirectory() as temp:
        for name, info in target['assets'].items():
            direct = f"https://github.com/{RELEASES}/releases/download/{target['tag']}/{name}"
            url = latest_link(target['tag'], name, attempts=7) if restored else direct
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
    latest = api('releases/latest')
    head, message = annotation(latest['tag_name'])
    record = receipt(message)
    require(record and publication(latest, head, record) == pair, 'Changed rollback target or Latest')
    context = RESTORED + str(old['id'])
    require(not markers(commit, context), 'Already rolled back this release')
    verify_downloads(target)
    require(observed(api('releases/latest')) == old, 'Latest changed during rollback verification')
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
    notice('Takeoff Pal rollback — ' + failed, result + '\n\n' + os.environ['REASON'])


if __name__ == '__main__':
    sys.exit(main(dict(discover=discover, classify=classify, restore=restore, report=report)))
