"""Additional publication checks only for automatic dispatches of Ship."""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auto_publish import candidate, identify, source, verify_authors
from recovery import verify_downloads
from release_common import (BOT, all_items, annotation, api, authorized_commit, digest, file_digest, main, output,
                            published, require)


def approved_draft():
    require(os.environ['GITHUB_RUN_ATTEMPT'] == '1', 'Automatic Ship requires a fresh Auto publish dispatch')
    match = re.fullmatch(r'(\d+)/(\d+)/([0-9a-f]{64})', os.environ['APPROVAL'])
    require(match and os.environ['GITHUB_ACTOR'] == BOT, 'Automatic approval must come from Auto publish')
    run_id, attempt, expected = match.groups()
    latest = api('releases/latest')
    draft = candidate(all_items('releases?per_page=100'), latest)
    require(draft and draft['tag_name'] == os.environ['TAG'], 'Selected draft changed')
    identity = identify(draft, latest)
    require(digest([os.environ['GITHUB_SHA'], identity]) == expected, 'Automatic approval no longer matches')
    return identity, run_id, attempt


def bind():
    identity, run_id, attempt = approved_draft()
    require(authorized_commit(run_id, attempt, os.environ['GITHUB_RUN_ID']) == os.environ['GITHUB_SHA'],
            'Missing matching successful Auto publish dispatch')
    root = Path(os.environ['RUNNER_TEMP'])
    commit = root / 'commit'
    require(commit.read_text().strip() == identity['source'], 'Checked source differs from automatic approval')
    local = {p.name: dict(bytes=p.stat().st_size, sha256=file_digest(p)) for p in (root / 'again').iterdir()}
    require(local == identity['assets'], 'Downloaded files differ from automatic approval')
    verify_downloads(identity['previous'])
    _, message = annotation(identity['previous']['tag'])
    output('bound', dict(identity=identity, base=source(message) if message else None,
                         attempt=os.environ['GITHUB_RUN_ATTEMPT']))


def fresh_draft():
    require(api('actions/workflows/recovery.yml')['state'] == 'active', 'Recovery workflow is not active')
    identity, _, _ = approved_draft()
    require(api('git/ref/heads/main')['object']['sha'] == os.environ['GITHUB_SHA'], 'Release evidence changed')
    proof = json.loads(os.environ.get('FRESH') or 'null')
    require(isinstance(proof, dict) and proof.get('attempt') == os.environ['GITHUB_RUN_ATTEMPT']
            and proof.get('identity') == digest(identity) and 0 <= time.time() - proof['at'] <= 120,
            'Missing or expired final verification')
    return identity, proof


def prepare():
    identity, proof = fresh_draft()
    verify_authors(identity['tag'], proof['required'])
    # The existing Ship tag command reads this file. Preserve the first
    # Estimator line used by the next Ship and seal the receipt beneath it.
    previous = identity['previous']
    current = {k: identity[k] for k in ('id', 'tag', 'assets')}
    with (Path(os.environ['RUNNER_TEMP']) / 'commit').open('w') as out:
        print(identity['source'], file=out)
        print(f"Auto Ship {os.environ['GITHUB_RUN_ID']}/{os.environ['GITHUB_RUN_ATTEMPT']} "
              f"{current['id']} {digest(current)} {previous['id']} {digest(previous)}", file=out)


def publish():
    identity, _ = fresh_draft()
    result = api(f"releases/{identity['id']}", '-X', 'PATCH', '-F', 'draft=false', '-F', 'prerelease=false',
                 '-f', 'make_latest=true')
    expected = {k: identity[k] for k in ('id', 'tag', 'assets')}
    require(published(result) == expected and published(api('releases/latest')) == expected,
            'Published files or Latest differ from approval. Check recovery immediately.')


if __name__ == '__main__':
    sys.exit(main(dict(bind=bind, prepare=prepare, publish=publish)))
