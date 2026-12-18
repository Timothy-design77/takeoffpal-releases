"""Shared release metadata and GitHub transport. Never forward CLI output to public logs."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RELEASES = 'Timothy-design77/takeoffpal-releases'
SHA = re.compile('[0-9a-f]{40}')
TAG = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
INSTALLERS = {'windows': 'TakeoffPal-Setup.exe', 'macos': 'TakeoffPal-Mac-arm64.dmg',
              'linux': 'TakeoffPal-Linux-x86_64.AppImage'}
ARCHIVE = 'TakeoffPal-Linux-x86_64.tar.gz'
FILES = set(INSTALLERS.values()) | {n + '.sha256' for n in INSTALLERS.values()} | {ARCHIVE}
FEED = {'latest.json', 'latest.json.sig'}
BOT = 'github-actions[bot]'


class Blocked(Exception):
    """Only fixed reasons or validated public fields may reach the summary."""


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def run(*cmd, stdout=subprocess.PIPE):
    result = subprocess.run(cmd, stdout=stdout, stderr=subprocess.PIPE)
    require(result.returncode == 0, f'{cmd[0]} failed. Check access and run status.')
    return result.stdout


def api(path, *args):
    return json.loads(run('gh', 'api', f'repos/{RELEASES}/{path}', *args))


def all_items(path):
    return [item for page in api(path, '--paginate', '--slurp') for item in page]


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def version(tag):
    match = TAG.fullmatch(tag)
    require(match, 'Expected a production version')
    return tuple(map(int, match.groups()))


def production(release):
    return (release['draft'] is False and release['prerelease'] is False and release.get('published_at')
            and isinstance(release.get('tag_name'), str) and TAG.fullmatch(release['tag_name']))


def assets(release):
    meta = {}
    for asset in release['assets']:
        name = asset['name']
        sha = re.fullmatch('sha256:([a-f0-9]{64})', asset.get('digest') or '')
        require(asset['state'] == 'uploaded' and sha and asset['size'] > 0 and name not in meta,
                'Missing or invalid release asset digest')
        meta[name] = {'bytes': asset['size'], 'sha256': sha[1]}
    require(meta.keys() in (FILES, FILES | FEED), 'Expected Ship installers, sidecars, archive and optional feed pair')
    return meta


def published_identity(release):
    require(production(release) and release.get('immutable') is True and type(release['id']) is int,
            'Expected an immutable published production release')
    return dict(id=release['id'], tag=release['tag_name'])


def published(release):
    return dict(published_identity(release), assets=assets(release))


def annotation(tag):
    version(tag)
    ref = api(f'git/ref/tags/{tag}')['object']
    if ref['type'] == 'tag':
        obj = api('git/tags/' + ref['sha'])
        require(obj['tag'] == tag, 'Tag name mismatch')
        ref, message = obj['object'], obj['message']
    else:
        message = None
    require(ref['type'] == 'commit' and SHA.fullmatch(ref['sha']), 'Invalid tag target')
    return ref['sha'], message


def markers(commit, prefix):
    """Append-only bot receipts. Read every page, including superseded statuses."""
    return [s for s in all_items(f'commits/{commit}/statuses?per_page=100')
            if s['context'].startswith(prefix) and s['state'] == 'success' and s['creator']['login'] == BOT]


def mark(commit, context, description):
    link = f"https://github.com/{RELEASES}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    status = api('statuses/' + commit, '-f', 'state=success', '-f', 'context=' + context,
                 '-f', 'description=' + description, '-f', 'target_url=' + link)
    require(status['context'] == context and status['description'] == description
            and status['state'] == 'success' and status['creator']['login'] == BOT, 'Receipt not confirmed')


def jobs(run_id, attempt):
    pages = api(f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100', '--paginate', '--slurp')
    return [job for page in pages for job in page['jobs']]


def workflow_run(name, run_id, attempt):
    row = api(f'actions/runs/{run_id}/attempts/{attempt}')
    require(row['path'] == f'.github/workflows/{name}.yml' and row['head_branch'] == 'main'
            and row['head_repository']['full_name'] == RELEASES and SHA.fullmatch(row['head_sha']),
            'Unexpected workflow provenance')
    return row


def authorized_commit(run_id, attempt, ship):
    row = workflow_run('auto-publish', run_id, attempt)
    if row['conclusion'] == 'success' and any(
            j['name'] == f'Authorize Ship {ship}' and j['conclusion'] == 'success' for j in jobs(run_id, attempt)):
        return row['head_sha']


def notice(title, body):
    summary(f'## {title}\n\n{body}')
    escaped = title.replace(':', '%3A')
    print(f'::error title={escaped}::{title}')
    raise Blocked(title)


def latest_link(tag, name, attempts=1):
    """Follow only the checked first hop. A stale or absent redirect is inconclusive."""
    direct = f'https://github.com/{RELEASES}/releases/download/{tag}/{name}'
    url = f'https://github.com/{RELEASES}/releases/latest/download/{name}'
    for attempt in range(attempts):
        if attempt:
            time.sleep(10)
        try:
            location = run('curl', '-sS', '--max-time', '20', '-o', os.devnull, '-w', '%{redirect_url}', url)
            if location.decode() == direct:
                return direct
        except Blocked:
            pass
    raise Blocked('Latest redirect has not settled on the expected release')


def summary(message):
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as out:
        print(message, file=out)


def output(name, data):
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
        print(name + '=' + json.dumps(data, separators=(',', ':')), file=out)


def main(commands):
    try:
        require(os.environ['GITHUB_REPOSITORY'] == RELEASES and os.environ['GITHUB_REF'] == 'refs/heads/main',
                'Only the releases main branch may run this workflow')
        commands[sys.argv[1]]()
    except Blocked as error:
        summary('**Blocked** — ' + str(error))
        return 1
    except Exception as error:
        summary(f'**Blocked** — {sys.argv[1]} failed ({type(error).__name__}).')
        return 1
    return 0
