"""Preflight and dispatch only. Ship remains the sole publisher."""
import hashlib
import importlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from estimator_gate import History
from recovery import ready
from release_common import (BOT, Blocked, FEED, HERE, INSTALLERS, RELEASES, SHA, TAG, all_items, annotation, api, assets,
                            authorized_commit, digest, file_digest, jobs, main, mark, markers, notice, output, production,
                            published, require, run, summary, version, workflow_run)

checker = importlib.import_module('check-e2e-record')
FOLDED_VERSION = 'v5.2.1'
TESTER = 'Timothy-design77'


def candidate(releases, latest):
    require(production(latest), 'No valid public Latest')
    floor = max(version(latest['tag_name']), version(FOLDED_VERSION))
    eligible = [r for r in releases if r['draft'] is True and r['prerelease'] is False
                and isinstance(r.get('tag_name'), str) and TAG.fullmatch(r['tag_name']) and version(r['tag_name']) > floor]
    if not eligible:
        return None
    selected = max(eligible, key=lambda r: version(r['tag_name']))
    require(sum(r.get('tag_name') == selected['tag_name'] for r in releases) == 1, 'Ambiguous release tag')
    return selected


def source(body):
    lines = [s for s in (body or '').splitlines() if s.startswith('Estimator ')]
    require(len(lines) == 1, 'Missing or ambiguous Estimator source')
    match = re.fullmatch(r'Estimator ([0-9a-f]{40})(?: \(combo/v5\.2\.0\))?', lines[0])
    require(match, 'Invalid Estimator source')
    return match[1]


def download(release, name, root):
    asset, = [a for a in release['assets'] if a['name'] == name]
    dest = root / name
    with dest.open('wb') as stream:
        run('gh', 'api', f"repos/{RELEASES}/releases/assets/{asset['id']}",
            '-H', 'Accept: application/octet-stream', stdout=stream)
    require(dest.stat().st_size == asset['size'] and asset['digest'] == 'sha256:' + file_digest(dest),
            'Downloaded asset differs from GitHub digest')
    return dest


def check_files(tag, meta, root):
    for name in INSTALLERS.values():
        side = (root / (name + '.sha256')).read_bytes().split()
        require(side and side[0] == meta[name]['sha256'].encode(), 'Installer sidecar mismatch')
    if 'latest.json' not in meta:
        return
    require(FEED <= meta.keys(), 'Incomplete update pair')
    note = json.loads((root / 'latest.json').read_bytes())
    entries = {'windows': INSTALLERS['windows']}
    if 'mac' in note:
        require(json.loads((HERE / 'signing-policy.json').read_text())['mac'] == 'required',
                'Ship requires Mac signing for a Mac update note')
        entries['mac'] = INSTALLERS['macos']
    for key, name in entries.items():
        url = f'https://github.com/{RELEASES}/releases/download/{tag}/{name}'
        require(note[key]['url'].lower() == url.lower() and note[key]['sha256'].lower() == meta[name]['sha256'],
                'Update note does not match the draft')


def manifest(setup):
    # Read one file to stdout, never unpack paths to the workspace or launch Setup.
    raw = run('7z', 'e', '-so', str(setup), '$PLUGINSDIR/build/build-manifest.json')
    sha = json.loads(raw)['source_commit']
    require(SHA.fullmatch(sha), 'Invalid Setup build manifest')
    return sha


def reports_failure(value):
    if isinstance(value, dict):
        return (value.get('used_workarounds') is True or value.get('failed') is True
                or value.get('result') is False or any(reports_failure(v) for v in value.values()))
    if isinstance(value, list):
        return any(reports_failure(v) for v in value)
    return isinstance(value, str) and re.search(r'\bfail(?:ed|ure|s|ing)?\b', value, re.I) is not None


def record(tag, platform, installer, records, seen=None):
    """Use live Ship's checker and bind retries to the actual record and its screenshots."""
    from PIL import Image

    folder = records / tag
    path = folder / f'{platform}.json'
    if not path.exists():
        return None
    require(not records.is_symlink() and not folder.is_symlink() and not path.is_symlink(), 'Unsafe record path')
    try:
        data = json.loads(path.read_bytes())
    except ValueError:
        return None
    if not isinstance(data, dict) or str(data.get('installer_sha256', '')).lower() != file_digest(installer):
        return None
    # A veto counts even when this platform needs no fresh proof or the record is incomplete.
    if reports_failure(data):
        return False
    steps = data.get('steps')
    if not isinstance(steps, dict):
        return None
    shots = {}
    for name, step in steps.items():
        if not isinstance(step, dict) or 'screenshot' not in step:
            continue
        require(isinstance(step['screenshot'], str), 'Invalid screenshot path')
        shot = folder / step['screenshot']
        require(not shot.is_symlink() and shot.resolve().is_relative_to(folder.resolve())
                and shot.is_file() and step.get('screenshot_sha256') == file_digest(shot),
                'Missing, unsafe or changed hands-on screenshot. Check screenshot_sha256.')
        shots[name] = shot
    if checker.problems(tag, platform, installer, records):
        return None
    if seen is None:
        seen = set()
    for name in checker.STEPS:
        shot = shots[name]
        try:
            with Image.open(shot, formats=('PNG', 'JPEG', 'WEBP')) as image:
                image.verify()
            with Image.open(shot, formats=('PNG', 'JPEG', 'WEBP')) as image:
                if getattr(image, 'n_frames', 1) != 1:
                    return None
                image.load()
                rgb = image.convert('RGB')
                if all(lo == hi for lo, hi in rgb.getextrema()):
                    return None
                pixels = rgb.size, hashlib.sha256(rgb.tobytes()).digest()
        except (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError):
            return None
        if pixels in seen:
            return None
        seen.add(pixels)
    return digest(data)  # includes each verified screenshot hash


def identify(draft, latest):
    return dict(tag=draft['tag_name'], id=draft['id'], source=source(draft['body']),
                assets=assets(draft), previous=published(latest))


def evidence_tree(tag, commit):
    return hashlib.sha256(run('git', 'ls-tree', '-r', '-z', commit, '--', 'e2e/' + tag)).hexdigest()


def manual_tag(row):
    # Dispatch inputs are absent from workflow_run. Only use logs for a negative hold.
    for job in jobs(row['id'], row['run_attempt']):
        if not job['name'].startswith('check ('):
            continue
        try:
            raw = run('gh', 'api', f"repos/{RELEASES}/actions/jobs/{job['id']}/logs")
        except Blocked:
            continue
        match = re.search(rb'(?m)^[0-9T:.-]+Z +TAG: ([^\r\n]+)\r?$', raw[:32768])
        if match:
            return match[1].decode()
    raise Blocked('Cannot identify failed manual Ship. Inspect its check logs.')


def check_ship(draft):
    # Check synchronously, including a failure while the private gate was running.
    rows = api('actions/workflows/ship.yml/runs?branch=main&per_page=100')['workflow_runs']
    tag = draft['tag_name']
    for row in rows:
        require(row['status'] == 'completed', 'A Ship run is active. Retry after it finishes.')
        if (row['actor']['login'] != BOT and row['conclusion'] in ('failure', 'timed_out', 'startup_failure')
                and all(a['updated_at'] <= row['run_started_at'] for a in draft['assets'])
                and evidence_tree(tag, row['head_sha']) == evidence_tree(tag, os.environ['GITHUB_SHA'])):
            require(manual_tag(row) != tag, 'Manual Ship failed on these files and records. Inspect Ship.')


def inventory():
    latest = api('releases/latest')
    draft = candidate(all_items('releases?per_page=100'), latest)
    if not draft:
        summary('No eligible production draft.')
        return
    identity = identify(draft, latest)
    anchor, message = annotation(latest['tag_name'])
    tag = identity['tag']
    key = 'ship/attempt/' + digest([tag, identity['source'], identity['assets'],
                                    evidence_tree(tag, os.environ['GITHUB_SHA'])])
    if dispatched(anchor, key):
        summary(f'Already dispatched {tag} with these files and records. Check Ship.')
        return
    root = Path(os.environ['RUNNER_TEMP']) / 'draft'
    root.mkdir()
    for platform, name in INSTALLERS.items():
        download(draft, name + '.sha256', root)
        if platform == 'windows' or (HERE.parent / 'e2e' / tag / f'{platform}.json').exists():
            download(draft, name, root)
    if 'latest.json' in identity['assets']:
        download(draft, 'latest.json', root)
    output('draft', dict(identity=identity, base=source(message) if message else None, key=key,
                         anchor=anchor, attempt=os.environ['GITHUB_RUN_ATTEMPT']))


def inspect_files():
    # No release token in the process parsing installers or decoding images.
    snap = json.loads(os.environ['DRAFT'])
    root = Path(os.environ['RUNNER_TEMP']) / 'draft'
    identity = snap['identity']
    check_files(identity['tag'], identity['assets'], root)
    require(manifest(root / INSTALLERS['windows']) == identity['source'], 'Draft notes differ from Setup build manifest')
    evidence(snap, root)


def evidence(snap, root):
    seen = set()
    snap['records'] = {p: record(snap['identity']['tag'], p, root / name, HERE.parent / 'e2e', seen)
                       for p, name in INSTALLERS.items()}
    output('snapshot', snap)


def ship_evidence():
    evidence(json.loads(os.environ['BOUND']), Path(os.environ['RUNNER_TEMP']) / 'again')


def required_platforms(changed, unknown):
    return [p for p in INSTALLERS if unknown or any(checker.touched(path, p) for path in changed)]


def verify(snap):
    history = History(Path(os.environ['RUNNER_TEMP']) / 'private')
    tip = history.pin()
    changed = history.verify(snap['base'], snap['identity']['source'], tip)
    require(history.current_tip() == tip, 'Estimator moved during checks')
    return dict(passed=True, snapshot=digest(snap), required=required_platforms(changed, changed is None))


def private():
    output('gate', verify(json.loads(os.environ['SNAPSHOT'])))


def tag_message(identity):
    previous = identity['previous']
    current = {k: identity[k] for k in ('id', 'tag', 'assets')}
    return (f"Estimator {identity['source']}\nAuto Ship {os.environ['GITHUB_RUN_ID']}/{os.environ['GITHUB_RUN_ATTEMPT']} "
            f"{current['id']} {digest(current)} {previous['id']} {digest(previous)}")


def reverify():
    snap = json.loads(os.environ['SNAPSHOT'])
    gate = verify(snap)
    records = decide(snap, gate)
    output('fresh', dict(at=int(time.time()), identity=digest(snap['identity']), attempt=snap['attempt'],
                         records=records, receipt=digest(tag_message(snap['identity']))))


def decide(snap, gate):
    s = snap['identity']
    tag = s['tag']
    required = gate['required']
    require(gate['passed'] is True and gate['snapshot'] == digest(snap) and isinstance(required, list)
            and set(required) <= INSTALLERS.keys(), 'Incomplete private verification')
    require(all(value is not False for value in snap['records'].values()),
            'A fresh-install test failed or needed a workaround. Investigate the build.')
    missing = [p for p in required if not snap['records'].get(p)]
    title = f"Waiting on Tim's hands-on test: {tag}"
    if missing:
        body = ('Please test the exact draft installers on fresh machines. Add a passing record and screenshots '
                f'for each platform under `e2e/{tag}/` following `e2e/README.md`.\n\n')
        for platform in missing:
            name = INSTALLERS[platform]
            body += f"- {platform} — {name} — SHA-256 `{s['assets'][name]['sha256']}`\n"
        notice(title, body)
    return [p for p in INSTALLERS if snap['records'].get(p)]


def verify_authors(tag, records):
    # GitHub associates a commit on the default branch with its introducing PR.
    checked = set()
    for platform in records:
        path = f'e2e/{tag}/{platform}.json'
        rows = api(f"commits?sha={os.environ['GITHUB_SHA']}&path={path}&per_page=1")
        require(len(rows) == 1 and SHA.fullmatch(rows[0].get('sha', '')), 'Missing record author')
        commit = rows[0]
        sha = commit['sha']
        signature = (commit.get('commit') or {}).get('verification') or {}
        require((commit.get('author') or {}).get('login') == TESTER
                and (commit.get('committer') or {}).get('login') in (TESTER, 'web-flow')
                and signature.get('verified') is True and signature.get('reason') == 'valid',
                'Unverified hands-on record author')
        if sha in checked:
            continue
        pulls = api(f'commits/{sha}/pulls')
        require(len(pulls) == 1, 'Expected a single tester PR for the hands-on record')
        pr = api(f"pulls/{pulls[0]['number']}")
        require(pr.get('merged_at') and pr['base']['ref'] == 'main' and pr['base']['repo']['full_name'] == RELEASES
                and (pr.get('user') or {}).get('login') == TESTER
                and (pr.get('merged_by') or {}).get('login') == TESTER,
                'Hands-on record must be opened and merged by the tester')
        checked.add(sha)


def installer_failed(job):
    if not job['name'].startswith('check ('):
        return False
    # A failed setup, checkout or artifact upload is not an installer verdict.
    if 'steps' not in job:
        return job['conclusion'] == 'failure'
    gates = ('Download the installer', 'Mac gate', 'Windows gate', 'Release gate', 'Fresh-install E2E record',
             'The Linux .tar.gz', 'Install, open, save and reopen')
    return any(s['conclusion'] == 'failure' and s['name'].startswith(gates) for s in job['steps'])


def dispatched(anchor, key):
    requests = [match for marker in markers(anchor, key) if marker['context'] == key
                if (match := re.fullmatch(r'request (\d+)/(\d+) ship (\d+)', marker['description']))]
    require(len(requests) <= 3, 'Automatic Ship retry limit reached (three retries). Inspect Ship before proceeding.')
    for match in requests:
        if not authorized_commit(*match.groups()):
            continue
        ship = workflow_run('ship', match[3], 1)
        if ship['status'] != 'completed' or ship['conclusion'] == 'success':
            return True
        if any(installer_failed(job) for job in jobs(match[3], 1)):
            return True
    return False


def recheck(snap):
    require(snap['attempt'] == os.environ['GITHUB_RUN_ATTEMPT'], 'Re-run all jobs for fresh gates')
    latest = api('releases/latest')
    draft = candidate(all_items('releases?per_page=100'), latest)
    require(draft and identify(draft, latest) == snap['identity'], 'Draft or Latest changed during checks')
    require(api('git/ref/heads/main')['object']['sha'] == os.environ['GITHUB_SHA'], 'Release branch changed')
    return draft, latest


def dispatch():
    snap = json.loads(os.environ['SNAPSHOT'])
    anchor, key = snap['anchor'], snap['key']
    if dispatched(anchor, key):
        summary('Already dispatched with these files and records. Check Ship.')
        return
    _, latest = recheck(snap)
    ready(latest)
    gate = json.loads(os.environ['GATE'])
    records = decide(snap, gate)
    verify_authors(snap['identity']['tag'], records)
    draft, _ = recheck(snap)
    check_ship(draft)
    tag = draft['tag_name']
    fingerprint = digest([os.environ['GITHUB_SHA'], snap['identity']])
    origin = f"{os.environ['GITHUB_RUN_ID']}/{snap['attempt']}"
    result = api('actions/workflows/ship.yml/dispatches', '-H', 'X-GitHub-Api-Version: 2026-03-10',
                 '-f', 'ref=main', '-f', 'inputs[tag]=' + tag, '-f', f'inputs[approval]={origin}/{fingerprint}')
    ship = result['workflow_run_id']
    require(type(ship) is int and ship > 0, 'Ship dispatch did not return a run ID')
    # Workflow concurrency serializes requests. Only a successful final job makes one binding.
    mark(anchor, key, f'request {origin} ship {ship}')
    output('ship', ship)
    summary(f'Started Ship for {tag}. Ship must still pass all its checks.')


if __name__ == '__main__':
    sys.exit(main(dict(inventory=inventory, inspect=inspect_files, private=private, dispatch=dispatch,
                       evidence=ship_evidence, reverify=reverify)))
