"""Preflight and dispatch only. Ship remains the sole publisher."""
import hashlib
import importlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from estimator_gate import History
from release_common import (FEED, HERE, INSTALLERS, RELEASES, SHA, TAG, all_items, annotation, api, assets,
                            digest, file_digest, issue, main, mark, markers, output, production, published,
                            require, run, summary, version)

checker = importlib.import_module('check-e2e-record')
FOLDED_VERSION = 'v5.2.1'


def candidate(releases, latest):
    require(production(latest), 'No valid public Latest')
    floor = max(version(latest['tag_name']), version(FOLDED_VERSION))
    eligible = [r for r in releases if r['draft'] is True and r['prerelease'] is False
                and TAG.fullmatch(r['tag_name']) and version(r['tag_name']) > floor]
    if not eligible:
        return None
    selected = max(eligible, key=lambda r: version(r['tag_name']))
    require(sum(r['tag_name'] == selected['tag_name'] for r in releases) == 1, 'Ambiguous release tag')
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


def check_files(draft, meta, root):
    for name in INSTALLERS.values():
        side = download(draft, name + '.sha256', root).read_bytes().split()
        require(side and side[0] == meta[name]['sha256'].encode(), 'Installer sidecar mismatch')
    if 'latest.json' not in meta:
        return
    require(FEED <= meta.keys(), 'Incomplete update pair')
    note = json.loads(download(draft, 'latest.json', root).read_bytes())
    entries = {'windows': INSTALLERS['windows']}
    if 'mac' in note:
        require(json.loads((HERE / 'signing-policy.json').read_text())['mac'] == 'required',
                'Ship requires Mac signing for a Mac update note')
        entries['mac'] = INSTALLERS['macos']
    for key, name in entries.items():
        url = f"https://github.com/{RELEASES}/releases/download/{draft['tag_name']}/{name}"
        require(note[key]['url'].lower() == url.lower() and note[key]['sha256'].lower() == meta[name]['sha256'],
                'Update note does not match the draft')


def manifest(setup):
    # Read one file to stdout, never unpack paths to the workspace or launch Setup.
    raw = run('7z', 'e', '-so', str(setup), '$PLUGINSDIR/build/build-manifest.json')
    sha = json.loads(raw)['source_commit']
    require(SHA.fullmatch(sha), 'Invalid Setup build manifest')
    return sha


def baseline(latest, message, root):
    if message is not None:
        return source(message)
    # v5.2.0 predates annotated Ship tags. Its immutable installer supplies
    # the PR range only. Ship still treats every front end as touched.
    return manifest(download(latest, INSTALLERS['windows'], root))


def record(tag, platform, installer, records):
    """Use live Ship's checker and bind retries to the actual record and its screenshots."""
    folder = records / tag
    path = folder / f'{platform}.json'
    if not path.exists():
        return None
    require(not folder.is_symlink() and not path.is_symlink(), 'Unsafe record path')
    problems = checker.problems(tag, platform, installer, records)
    try:
        data = json.loads(path.read_bytes())
    except ValueError:
        return None
    if problems:
        # A recorded customer failure on these bytes needs investigation.
        # Do not ask Tim to repeat the same failing test.
        if (isinstance(data, dict) and str(data.get('installer_sha256', '')).lower() == file_digest(installer)
                and (data.get('result') == 'fail' or data.get('used_workarounds') is True or
                     any(isinstance(step, dict) and step.get('result') == 'fail'
                         for step in (data.get('steps') or {}).values()))):
            return False
        return None
    shots = []
    for name in checker.STEPS:
        shot = folder / data['steps'][name]['screenshot']
        require(not shot.is_symlink() and shot.resolve().is_relative_to(folder.resolve()), 'Unsafe screenshot path')
        shots.append(file_digest(shot))
    return digest([data, shots])


def identify(draft, latest):
    return dict(tag=draft['tag_name'], id=draft['id'], source=source(draft['body']),
                assets=assets(draft), previous=published(latest))


def manual_key(identity, commit):
    # Unlike an automatic reservation, Ship has no extra inputs identifying
    # which platforms mattered. Bind to the complete record folder at dispatch.
    tree = run('git', 'ls-tree', '-r', '-z', commit, '--', 'e2e/' + identity['tag'])
    return 'ship/manual/' + digest([identity['tag'], identity['assets'], hashlib.sha256(tree).hexdigest()])


def failed_manual():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())['workflow_run']
    require(event['path'] == '.github/workflows/ship.yml' and event['head_branch'] == 'main'
            and event['head_repository']['full_name'] == RELEASES and event['event'] == 'workflow_dispatch'
            and SHA.fullmatch(event['head_sha']), 'Unexpected Ship event')
    # Workflow-run metadata omits workflow_dispatch inputs. Read only the
    # public check job's initial runner-generated TAG environment line. Never
    # emit logs or take any positive authorization from them.
    path = f"actions/runs/{event['id']}/attempts/{event['run_attempt']}/jobs"
    rows = api(path)['jobs']
    tag = None
    for job in rows:
        if not job['name'].startswith('check ('):
            continue
        raw = run('gh', 'api', f"repos/{RELEASES}/actions/jobs/{job['id']}/logs")
        match = re.search(rb'(?m)^[0-9T:.-]+Z +TAG: (v[0-9]+\.[0-9]+\.[0-9]+)\s*$', raw[:32768])
        if match:
            tag = match[1].decode()
            break
    require(tag, 'No public tag in the failed manual Ship check log')
    latest = api('releases/latest')
    releases = all_items('releases?per_page=100')
    draft = candidate([r for r in releases if r['tag_name'] == tag], latest)
    if not draft or any(a['updated_at'] > event['run_started_at'] for a in draft['assets']):
        return
    identity = identify(draft, latest)
    key = manual_key(identity, event['head_sha'])
    anchor, _ = annotation(latest['tag_name'])
    if not markers(anchor, key):
        mark(anchor, key, f'Observed failed manual Ship for {tag}')


def inventory():
    latest = api('releases/latest')
    draft = candidate(all_items('releases?per_page=100'), latest)
    if not draft:
        summary('No eligible production draft.')
        return
    snap = identify(draft, latest)
    tag = snap['tag']
    anchor, message = annotation(latest['tag_name'])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        check_files(draft, snap['assets'], root)
        base = baseline(latest, message, root)
        setup = download(draft, INSTALLERS['windows'], root)
        require(manifest(setup) == snap['source'], 'Draft notes differ from Setup build manifest')
        records = HERE.parent / 'e2e'
        proof = {}
        for platform, name in INSTALLERS.items():
            if (records / tag / f'{platform}.json').exists():
                installer = setup if platform == 'windows' else download(draft, name, root)
                proof[platform] = record(tag, platform, installer, records)
    output('snapshot', dict(identity=snap, base=base, unknown=message is None, records=proof, anchor=anchor,
                            attempt=os.environ['GITHUB_RUN_ATTEMPT']))


def required_platforms(changed, unknown):
    return [p for p in INSTALLERS if unknown or any(checker.touched(path, p) for path in changed)]


def private():
    snap = json.loads(os.environ['SNAPSHOT'])
    history = History(Path(os.environ['RUNNER_TEMP']) / 'private')
    tip = history.pin()
    changed = history.verify(snap['base'], snap['identity']['source'], tip)
    require(history.current_tip() == tip, 'Estimator moved during checks')
    output('gate', dict(passed=True, snapshot=digest(snap), required=required_platforms(changed, snap['unknown'])))


def decide(snap, gate):
    s = snap['identity']
    tag = s['tag']
    required = gate['required']
    require(gate['passed'] is True and gate['snapshot'] == digest(snap) and isinstance(required, list)
            and set(required) <= INSTALLERS.keys(), 'Incomplete private verification')
    evidence = {p: snap['records'].get(p) for p in required}
    require(all(value is not False for value in evidence.values()),
            'A fresh-install test failed or needed a workaround. Investigate the build.')
    missing = [p for p in required if not evidence[p]]
    title = f"Waiting on Tim's hands-on test: {tag}"
    if missing:
        body = ('Please test the exact draft installers on fresh machines. Add a passing record and screenshots '
                f'for each platform under `e2e/{tag}/` following `e2e/README.md`.\n\n')
        for platform in missing:
            name = INSTALLERS[platform]
            body += f"- {platform} — {name} — SHA-256 `{s['assets'][name]['sha256']}`\n"
        issue(title, body)
        summary(f'## {title}\n\n{body}')
        return
    issue(title, '')
    # Reserve before starting Ship, even if the dispatch response is lost.
    # Neither a new run ID, a main push nor an unrelated comment resets it.
    key = 'ship/attempt/' + digest([tag, s['source'], s['assets'], evidence])
    if markers(snap['anchor'], key) or markers(snap['anchor'], manual_key(s, os.environ['GITHUB_SHA'])):
        summary(f'Already attempted {tag} with these files and records. Check the Ship run.')
        return
    mark(snap['anchor'], key, f'Reserved automatic Ship attempt for {tag}')
    output('ready', True)


def recheck(snap):
    require(snap['attempt'] == os.environ['GITHUB_RUN_ATTEMPT'], 'Re-run all jobs for fresh gates')
    latest = api('releases/latest')
    draft = candidate(all_items('releases?per_page=100'), latest)
    require(draft and identify(draft, latest) == snap['identity'], 'Draft or Latest changed during checks')
    require(api('git/ref/heads/main')['object']['sha'] == os.environ['GITHUB_SHA'], 'Release branch changed')


def reserve():
    snap = json.loads(os.environ['SNAPSHOT'])
    runs = api('actions/workflows/ship.yml/runs?branch=main&per_page=100')['workflow_runs']
    if any(row['status'] != 'completed' for row in runs):
        summary('A Ship run is active. Check the draft again after it finishes.')
        return
    recheck(snap)
    decide(snap, json.loads(os.environ['GATE']))


def dispatch():
    snap = json.loads(os.environ['SNAPSHOT'])
    recheck(snap)
    tag = snap['identity']['tag']
    run('gh', 'workflow', 'run', 'ship.yml', '-R', RELEASES, '--ref', 'main', '-f', 'tag=' + tag)
    summary(f'Started Ship for {tag}. Ship must still pass all its checks.')


if __name__ == '__main__':
    sys.exit(main(dict(inventory=inventory, private=private, reserve=reserve, dispatch=dispatch,
                       failed_manual=failed_manual)))
