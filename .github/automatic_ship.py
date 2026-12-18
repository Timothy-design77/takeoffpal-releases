"""Additional publication checks only for automatic dispatches of Ship."""
import json
import os
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auto_publish import candidate, identify, source, tag_message, verify_authors
from recovery import receipt, verify_downloads
from release_common import (BOT, RELEASES, SHA, all_items, annotation, api, authorized_commit, digest, file_digest, main,
                            output, published, require, run, summary, version)


def approval():
    require(os.environ['GITHUB_RUN_ATTEMPT'] == '1', 'Automatic Ship requires a fresh Auto publish dispatch')
    match = re.fullmatch(r'(\d+)/(\d+)/([0-9a-f]{64})', os.environ['APPROVAL'])
    require(match and os.environ['GITHUB_ACTOR'] == BOT, 'Automatic approval must come from Auto publish')
    return match.groups()


def approved_draft():
    run_id, attempt, expected = approval()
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
    verify_authors(identity['tag'], proof['records'])
    # The shared tag command supplies the Estimator prefix.
    message = tag_message(identity)
    require(proof.get('receipt') == digest(message), 'Missing or mismatched automatic tag receipt')
    (Path(os.environ['RUNNER_TEMP']) / 'commit').write_text(message.removeprefix('Estimator ') + '\n')


def publish():
    identity, _ = fresh_draft()
    result = api(f"releases/{identity['id']}", '-X', 'PATCH', '-F', 'draft=false', '-F', 'prerelease=false',
                 '-f', 'make_latest=true')
    expected = {k: identity[k] for k in ('id', 'tag', 'assets')}
    require(published(result) == expected and published(api('releases/latest')) == expected,
            'Published files or Latest differ from approval. Check recovery immediately.')


def cleanup():
    # Expiry prevents publication, but must not prevent cleanup on a fresh runner.
    approval()
    tag = os.environ['TAG']
    version(tag)
    ref = 'refs/tags/' + tag
    refs = [r['object'] for r in api('git/matching-refs/tags/' + tag) if r['ref'] == ref]
    if not refs:
        return
    obj, = refs
    oid = obj['sha']
    require(obj['type'] == 'tag' and SHA.fullmatch(oid), 'Unexpected release tag. Leaving it untouched.')
    annotated = api('git/tags/' + oid)
    message = annotated['message'].rstrip('\n')
    record = receipt(message)
    require(annotated['sha'] == oid and annotated['tag'] == tag and annotated['object']['type'] == 'commit'
            and annotated['object']['sha'] == os.environ['GITHUB_SHA']
            and record and record[:2] == (os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_RUN_ATTEMPT'])
            and digest(message) == json.loads(os.environ['FRESH'])['receipt'],
            'Tag does not match this automatic Ship receipt. Leaving it untouched.')
    release = api('releases/' + record[2])
    require(str(release['id']) == record[2] and release['tag_name'] == tag
            and release['draft'] is True and release['published_at'] is None,
            'Cannot confirm unpublished draft. Leaving the tag untouched.')
    # Lease the annotated object itself, never its peeled commit or a name alone.
    with tempfile.NamedTemporaryFile('w', dir=os.environ['RUNNER_TEMP']) as key:
        print(os.environ['DEPLOY_KEY'], file=key)
        key.flush()
        ssh = f'ssh -i {shlex.quote(key.name)} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new'
        run('git', '-c', 'core.sshCommand=' + ssh, 'push', '-q', f'--force-with-lease={ref}:{oid}',
            f'git@github.com:{RELEASES}.git', ':' + ref)
    summary(f'Removed this automatic Ship tag for unpublished {tag}.')


if __name__ == '__main__':
    sys.exit(main(dict(bind=bind, prepare=prepare, publish=publish, cleanup=cleanup)))
