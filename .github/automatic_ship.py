"""Additional publication checks only for automatic dispatches of Ship."""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auto_publish import candidate, identify
from recovery import verify_downloads
from release_common import (BOT, all_items, api, digest, file_digest, jobs, main, published, require, workflow_run)


def approved_draft():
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
    auto = workflow_run('auto-publish', run_id, attempt)
    require(auto['head_sha'] == os.environ['GITHUB_SHA'] and auto['conclusion'] == 'success'
            and any(j['name'] == 'Authorize Ship ' + os.environ['GITHUB_RUN_ID'] and j['conclusion'] == 'success'
                    for j in jobs(run_id, attempt)), 'Missing matching successful Auto publish dispatch')
    root = Path(os.environ['RUNNER_TEMP'])
    commit = root / 'commit'
    require(commit.read_text().strip() == identity['source'], 'Checked source differs from automatic approval')
    local = {p.name: dict(bytes=p.stat().st_size, sha256=file_digest(p)) for p in (root / 'again').iterdir()}
    require(local == identity['assets'], 'Downloaded files differ from automatic approval')
    # The existing Ship tag command reads this file. Preserve the first
    # Estimator line used by the next Ship and seal the receipt beneath it.
    previous = identity['previous']
    verify_downloads(previous)
    current = {k: identity[k] for k in ('id', 'tag', 'assets')}
    with commit.open('a') as out:
        print(f"Auto Ship {os.environ['GITHUB_RUN_ID']}/{os.environ['GITHUB_RUN_ATTEMPT']} "
              f"{current['id']} {digest(current)} {previous['id']} {digest(previous)}", file=out)


def publish():
    require(api('actions/workflows/recovery.yml')['state'] == 'active', 'Recovery workflow is not active')
    identity, _, _ = approved_draft()
    result = api(f"releases/{identity['id']}", '-X', 'PATCH', '-F', 'draft=false', '-F', 'prerelease=false',
                 '-f', 'make_latest=true')
    expected = {k: identity[k] for k in ('id', 'tag', 'assets')}
    require(published(result) == expected and published(api('releases/latest')) == expected,
            'Published files or Latest differ from approval. Check recovery immediately.')


if __name__ == '__main__':
    sys.exit(main(dict(bind=bind, publish=publish)))
