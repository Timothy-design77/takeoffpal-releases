"""Select, reserve and verify one release. Only Ship pushes the tag and publishes the draft."""
from datetime import date
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TIM = 'Timothy-design77'
REPO = TIM + '/takeoffpal-releases'
SHA = re.compile('[0-9a-f]{40}')
TAG = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
INSTALLERS = {'windows': 'TakeoffPal-Setup.exe', 'macos': 'TakeoffPal-Mac-arm64.dmg',
              'linux': 'TakeoffPal-Linux-x86_64.AppImage'}
FILES = set(INSTALLERS.values()) | {n + '.sha256' for n in INSTALLERS.values()} | {'TakeoffPal-Linux-x86_64.tar.gz'}
CHECK = runpy.run_path(str(Path(__file__).with_name('check-e2e-record.py')))
MAX_ATTEMPTS = 2
env = os.environ

class Blocked(Exception):
    """Only fixed messages and validated public values can go to the summary."""

class Unavailable(Blocked):
    """Inconclusive. Never roll back on transport errors."""

def require(ok, reason):
    if not ok:
        raise Blocked(reason)

def main(command):
    try:
        command()
        return 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, Blocked) else f'Release check failed ({type(exc).__name__})'
        print('::error::' + message.splitlines()[0])
        with open(env['GITHUB_STEP_SUMMARY'], 'a') as out:
            print('## ' + message, file=out)
        return 1

def output(name, value):
    with open(env['GITHUB_OUTPUT'], 'a') as out:
        print(f'{name}={value}', file=out)

def run(*args):
    result = subprocess.run(args, capture_output=True)
    if result.returncode:
        raise Unavailable(f'{args[0]} failed. Check access and run status.')
    return result.stdout

def api(path, *args):
    return json.loads(run('gh', 'api', f'repos/{REPO}/{path}', *args))

def git(*args):
    return run('git', *args).decode().strip()

def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

def candidate(rows, latest):
    def version(tag):
        return tuple(map(int, TAG.fullmatch(tag).groups()))

    floor = max(version(public(latest)['tag']), (5, 2, 1))
    drafts = [r for r in rows if r['draft'] is True and r['prerelease'] is False
              and TAG.fullmatch(r['tag_name'] or '') and version(r['tag_name']) > floor]
    if drafts:
        draft = max(drafts, key=lambda r: version(r['tag_name']))
        require(sum(r['tag_name'] == draft['tag_name'] for r in rows) == 1, 'Ambiguous release tag')
        return draft

def assets(row):
    result = {}
    for item in row['assets']:
        name = item['name']
        sha = re.fullmatch('sha256:([a-f0-9]{64})', item.get('digest') or '')
        require(item['state'] == 'uploaded' and item['size'] > 0 and sha and name not in result,
                'Invalid or duplicate asset')
        result[name] = [item['size'], sha[1]]
    require(result.keys() in (FILES, FILES | {'latest.json', 'latest.json.sig'}), 'Wrong release files')
    return result

def identity(row):
    return dict(release_id=row['id'], tag=row['tag_name'], assets_digest=digest(assets(row)))

def public(row):
    require(row.get('immutable') is True and row['draft'] is False and row['prerelease'] is False
            and TAG.fullmatch(row['tag_name'] or ''), 'Expected an immutable production release')
    return identity(row)

def pins(draft, latest):
    lines = [line for line in (draft['body'] or '').splitlines() if line.startswith('Estimator ')]
    source = len(lines) == 1 and re.fullmatch(r'Estimator ([a-f0-9]{40})(?: \(combo/v5\.2\.0\))?', lines[0])
    require(source, 'Missing or ambiguous Estimator source')
    return dict(identity(draft), commit=source[1], latest_id=latest['id'])

def provenance(paths):
    commits = {git('--literal-pathspecs', 'log', '-1', '--first-parent', '-m', '--format=%H', '--', path)
               for path in paths}
    for sha in commits:
        require(SHA.fullmatch(sha), 'Missing evidence commit')
        commit = api(f'commits/{sha}')
        signature = commit['commit']['verification']
        require(signature['verified'] is True and signature['reason'] == 'valid'
                and (commit['author'] or {}).get('login') == TIM
                and (commit['committer'] or {}).get('login') in (TIM, 'web-flow'),
                'Unverified hands-on evidence')
        pulls = api(f'commits/{sha}/pulls')
        require(len(pulls) == 1, 'Expected one introducing PR for hands-on evidence')
        pr = api(f"pulls/{pulls[0]['number']}")
        require(pr['merged_at'] and pr['base']['ref'] == 'main' and pr['base']['repo']['full_name'] == REPO
                and pr['user']['login'] == (pr['merged_by'] or {}).get('login') == TIM,
                'Expected Tim to open and merge proof')

def no_duplicates(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'Duplicate E2E key')
    return obj

def records(tag, installers):
    folder = Path('e2e') / tag
    require(not folder.parent.is_symlink() and not folder.is_symlink(), 'Unsafe evidence folder')
    paths, seen, passed = [], set(), []
    for platform, sha in installers.items():
        path = folder / (platform + '.json')
        require(not path.is_symlink(), 'Unsafe record path')
        if not path.exists():
            continue
        error = f'Invalid or failing {platform} hands-on record for {tag}'
        try:
            r = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=no_duplicates)
            steps = r['steps']
            require(r.keys() == {'installer_sha256', 'fresh_install', 'used_workarounds', 'result',
                                 'tester', 'machine', 'date', 'steps'} and steps.keys() == set(CHECK['STEPS'])
                    and r['result'] == 'pass' and r['fresh_install'] is True and r['used_workarounds'] is False
                    and all(isinstance(r[k], str) and r[k].strip() for k in ('machine', 'tester'))
                    and date.fromisoformat(r['date']).isoformat() == r['date']
                    and re.fullmatch('[a-fA-F0-9]{64}', r['installer_sha256']), error)
            for step in steps.values():
                require(step.keys() == {'result', 'screenshot'} and step['result'] == 'pass', error)
                shot = folder / step['screenshot']
                require(shot.name == step['screenshot'] and not shot.is_symlink()
                        and shot.is_file() and shot.stat().st_size, error)
                checksum = file_meta(shot)[1]
                require(checksum not in seen, 'Repeated hands-on screenshot')
                seen.add(checksum)
                paths.append(shot)
        except (ValueError, TypeError, AttributeError, KeyError, OSError):
            raise Blocked(error)
        paths.append(path)
        if r['installer_sha256'].lower() == sha:
            passed.append(platform)
    provenance(paths)
    return passed

def pages(path):
    return api(path + '?per_page=100', '--paginate', '--slurp')

def select():
    latest = api('releases/latest')
    return latest, candidate([r for page in pages('releases') for r in page], latest)

def available(s):
    if env['GITHUB_EVENT_NAME'] != 'workflow_dispatch':
        count = sum(r['context'] == s['key'] for page in pages(f"commits/{s['anchor']}/statuses") for r in page)
        require(count < MAX_ATTEMPTS, f"{s['pins']['tag']} exhausted {MAX_ATTEMPTS} attempts. "
                "Fix the failure, then choose Run workflow in Auto publish.")
    return all(r['status'] == 'completed' for p in pages('actions/workflows/ship.yml/runs') for r in p['workflow_runs'])

def find():
    latest, draft = select()
    if not draft:
        return
    p = pins(draft, latest)
    tag, ref = p['tag'], 'refs/tags/' + latest['tag_name']
    tree = git('ls-tree', 'HEAD', '--', 'e2e/' + tag)
    key = 'ship/attempt/' + digest([tag, p['commit'], p['assets_digest'], tree])
    s = dict(pins=p, key=key, anchor=git('rev-parse', ref + '^{commit}'))
    if not available(s):
        return
    require(not delivery(latest, head=True), 'Cannot confirm previous release downloads')
    annotation = git('cat-file', '-p', ref) if git('cat-file', '-t', ref) == 'tag' else ''
    base = re.findall(r'^Estimator ([a-f0-9]{40})$', annotation, re.M)
    meta = assets(draft)
    installers = {platform: meta[name][1] for platform, name in INSTALLERS.items()}
    return dict(s, base=base[0] if len(base) == 1 else None, installers=installers, records=records(tag, installers))

def recheck(p):
    require(env['GITHUB_RUN_ATTEMPT'] == '1', 'Use Run workflow for a fresh attempt')
    latest, draft = select()
    require(draft and pins(draft, latest) == p, 'Latest or draft changed')
    require(api('git/ref/heads/main')['object']['sha'] == env['GITHUB_SHA'], 'main moved')
    return identity(latest)

def reserve(s):
    recheck(s['pins'])
    require(available(s), 'Ship active')
    description = 'run ' + env['GITHUB_RUN_ID']
    status = api('statuses/' + s['anchor'], '-f', 'state=success', '-f', 'context=' + s['key'],
                 '-f', 'description=' + description)
    require(status.get('context') == s['key'] and status['description'] == description and status['state'] == 'success'
            and status['creator']['login'] == 'github-actions[bot]', 'Attempt write unconfirmed')
    output('ok', 'true')

def file_meta(path):
    with path.open('rb') as stream:
        return [path.stat().st_size, hashlib.file_digest(stream, 'sha256').hexdigest()]

def pre_publish(p):
    root = Path(env['RUNNER_TEMP'])
    legs = list((root / 'verified').glob('verified-*'))
    require(len(legs) == 3 and all((leg / 'commit').is_file() and (leg / 'commit').read_text().strip() == p['commit']
                                   for leg in legs), 'Unexpected Estimator commit')
    require(digest({f.name: file_meta(f) for f in (root / 'again').iterdir()}) == p['assets_digest'],
            'Downloaded draft differs from reservation')
    previous = recheck(p)
    require(0 <= time.time() - int(env['GATE_AT']) <= 120, 'Estimator gate expired before tagging')
    output('snapshot', json.dumps(dict(pins=p, previous=previous)))

def curl(url, *args):
    dest = () if '--output' in args else ('--output', os.devnull)
    return run('curl', '-q', '-sS', '--proto', '=https', '--max-time', '120', *dest, *args,
               '-w', '%{http_code} %{redirect_url}', url).decode().split(' ', 1)

def delivery(row, direct=False, head=False):
    root = f'https://github.com/{REPO}/releases'
    errors = {}
    with tempfile.TemporaryDirectory() as tmp:
        for name, meta in assets(row).items():
            url = f"{root}/download/{row['tag_name']}/{name}"
            try:
                if not (direct or head):
                    code, redirect = curl(f'{root}/latest/download/{name}')
                    require(code not in ('404', '410'), f'Missing Latest download for {name}')
                    if not code.startswith('3') or redirect != url:
                        raise Unavailable(f'Latest redirect unsettled for {name}')
                path = Path(tmp) / name
                args = ('--head',) if head else ('--output', str(path))
                code, _ = curl(url, '--location', *args)
                require(code not in ('404', '410'), f'Missing download for {name}')
                if code != '200':
                    raise Unavailable(f'Cannot confirm download for {name}')
                require(head or file_meta(path) == meta, f'Wrong public bytes for {name}')
            except Blocked as exc:
                errors[name] = exc
            except OSError:
                errors[name] = Unavailable(f'Cannot read download for {name}')
    return errors

def verify_latest(p):
    """Require consecutive definitive failures of the same asset or release metadata."""
    previous = set()
    for attempt in range(4):
        try:
            latest = api('releases/latest')
            if latest['id'] != p['release_id']:
                raise Unavailable('Latest differs from expected release')
            require(public(latest).items() <= p.items(), 'Public release differs from expected files')
            errors = delivery(latest)
        except Blocked as exc:
            errors = {'release': exc}
        if not errors:
            return
        bad = {key for key, error in errors.items() if not isinstance(error, Unavailable)}
        if attempt == 3:
            if confirmed := previous & bad:
                return str(errors[min(confirmed)])
            raise Unavailable(f"{p['tag']} unconfirmed. {next(iter(errors.values()))}")
        previous = bad
        time.sleep(20)

def rollback(p, prev, reason):
    target = f"releases/{prev['release_id']}"
    try:
        old = api(target)
        require(public(old) == prev, 'Unsafe rollback target')
        require(not delivery(old, direct=True), 'Cannot confirm predecessor downloads')
        require(api('releases/latest')['id'] == p['release_id'], 'Latest moved before rollback')
    except Exception as exc:
        detail = str(exc) if isinstance(exc, Blocked) else f'Cannot verify predecessor or Latest ({type(exc).__name__})'
        raise Blocked(f"{p['tag']} rollback aborted. {detail}\n\n{reason}")
    title = f"Takeoff Pal rollback — {p['tag']} -> {prev['tag']}"
    try:
        api(target, '-X', 'PATCH', '-f', 'make_latest=true')
        require(not verify_latest(prev), 'Rollback delivery failed')
    except Exception:
        raise Blocked(f'{title} (unconfirmed)\n\n{reason}. Check Latest and public links immediately.')
    raise Blocked(f'{title}\n\n{reason}')

def publish(s):
    p = s['pins']
    require(env['GITHUB_RUN_ATTEMPT'] == '1', 'Use Run workflow for a fresh attempt')
    target = f"releases/{p['release_id']}"
    draft = api(target)
    require(draft['draft'] is True and draft['prerelease'] is False and pins(draft, api('releases/latest')) == p,
            'Latest or draft changed before publishing')
    try:
        api(target, '-X', 'PATCH', '-F', 'draft=false', '-F', 'prerelease=false', '-f', 'make_latest=true')
    finally:
        # A lost PATCH response may still have made this release Latest.
        if reason := verify_latest(p):
            rollback(p, s['previous'], reason)

def cli():
    command = sys.argv[1]
    if command == 'find':
        if snapshot := find():
            output('snapshot', json.dumps(snapshot))
    elif command == 'pre_publish':
        pre_publish(json.loads(env['PINS']))
    elif command == 'reserve':
        reserve(json.loads(env['SNAPSHOT']))
    else:
        require(command == 'publish', 'Unknown command')
        publish(json.loads(env['SNAPSHOT']))


if __name__ == '__main__':
    sys.exit(main(cli))
