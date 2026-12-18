"""Read only the release PR and its CI. Never check out or execute Estimator code."""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auto_publish import CHECK, INSTALLERS, SHA, Blocked, env, main, output, require, run

LINE = 'combo/v5.2.0'
REPO = 'Timothy-design77/Estimator'
REQUIRED = {'repository-ci', 'frontend-ci', 'change-form', 'windows-installer-ci'}
TRUSTED = {'Timothy-design77', 'bentelega2020'}
ALIASES = {'astra 6.3': 'astra', 'astra 6.3 xhigh': 'astra', 'gemini 4 neon': 'neon',
           'gemini 4 neon xhigh': 'neon', 'security review': 'security', 'security-review': 'security'}

def pages(path):
    return json.loads(run('gh', 'api', '--paginate', '--slurp', f'repos/{REPO}/{path}?per_page=100'))

def items(path):
    return [row for page in pages(path) for row in page]

def checks(sha):
    # filter=latest is GitHub's default. Never accept a truncated response.
    data = pages(f'commits/{sha}/check-runs')
    runs = [row for page in data for row in page['check_runs']]
    require(data and all(page['total_count'] == len(runs) for page in data)
            and len({row['id'] for row in runs}) == len(runs)
            and all(row['head_sha'] == sha for row in runs), 'Incomplete check run list')
    return runs

def ci_problems(merge, head, verify_fallback):
    def required(rows):
        return [r for r in rows if (r.get('app') or {}).get('slug') == 'github-actions' and r['name'] in REQUIRED]

    runs, commits = checks(merge), [merge]
    chosen = required(runs)
    if not chosen and head != merge:
        verify_fallback()
        runs += checks(head)
        chosen = required(runs)
        commits.append(head)
    errors = []
    for sha in commits:
        latest = {}
        for status in items(f'commits/{sha}/statuses'):
            latest.setdefault(status['context'], status['state'])
        if set(latest.values()) - {'success'}:
            errors.append('CI commit status failed or pending')
    if any(r['status'] != 'completed' or r['conclusion'] not in ('success', 'skipped', 'neutral') for r in runs):
        errors.append('CI check failed or unfinished')
    if {r['name'] for r in chosen} != REQUIRED or any(r['conclusion'] != 'success' for r in chosen):
        errors.append('CI missing or unsuccessful')
    return errors

def reviews(comments, head):
    events = []
    for c in comments:
        if c.get('state') == 'DISMISSED' or (c.get('user') or {}).get('login') not in TRUSTED:
            continue
        if c.get('state') == 'CHANGES_REQUESTED':
            return ['Unresolved change request']
        when = max(c.get(k) or '' for k in ('submitted_at', 'created_at', 'updated_at'))
        events.append((when, c.get('body') or ''))
    latest = {}
    for i, (when, body) in enumerate(sorted(events)):
        fence = None
        for j, line in enumerate(body.splitlines()):
            if fence:
                if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                    fence = None
                continue
            if marker := re.match(r'\s*(`{3,}|~{3,})', line):
                fence = marker[1]
                continue
            m = re.fullmatch(r'\s*(.+?)\s+on\s+([0-9a-f]{40})\s*:\s*VERDICT:\s*([A-Z_]+)\s*', line)
            if not m or m[2] != head:
                continue
            alias = ' '.join(m[1].lower().lstrip('@').split())
            name = ALIASES.get(alias, alias)
            require(when, 'Review time missing')
            if name in latest and latest[name][0] == when and latest[name][1] != i:
                require(latest[name][3] == m[3], 'Ambiguous review order')
            latest[name] = when, i, j, m[3]
    if any(v[3] != 'PASS' for v in latest.values()):
        return ['Unresolved blocking review']
    if not {'astra', 'codex'} & latest.keys() or 'neon' not in latest:
        return ['Missing Astra or Codex PASS and Neon PASS']
    neon = latest['neon']
    if any(name != 'neon' and (v[0] > neon[0] or (v[0] == neon[0] and (v[1] != neon[1] or v[2] >= neon[2])))
           for name, v in latest.items()):
        return ['Neon must pass last']
    return []

def merged_pr(sha, parents, pulls):
    matches = [pr for pr in pulls if pr.get('merged_at') and pr['merge_commit_sha'] == sha
               and pr['base']['ref'] == LINE and pr['base']['repo']['full_name'] == REPO]
    require(len(matches) == 1, 'Missing or ambiguous merged PR on the release line')
    pr = matches[0]
    head = pr['head']['sha']
    require(SHA.fullmatch(head) and type(pr['number']) is int and
            (len(parents) == 1 or parents[1:] == [head]), 'Unverified merged PR head')
    return pr['number'], head


class History:
    def __init__(self, path):
        self.path = Path(path)

    def git(self, *args):
        return run('git', '-C', str(self.path), *args)

    def fetch(self, ref):
        self.git('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
                 'fetch', '-q', '--no-tags', '--filter=blob:none', f'https://github.com/{REPO}.git', ref)
        return self.git('rev-parse', 'FETCH_HEAD').decode().strip()

    def pin(self):
        self.path.mkdir()
        self.git('init', '--bare', '-q')
        return self.fetch('refs/heads/' + LINE)

    def current_tip(self):
        return json.loads(run('gh', 'api', f'repos/{REPO}/git/ref/heads/{LINE}'))['object']['sha']

    def verify(self, base, sha, tip):
        history = self.git('rev-list', '--first-parent', tip).decode().splitlines()
        require(sha in history, 'Draft commit is not on combo/v5.2.0')
        parents = self.git('show', '-s', '--format=%P', sha).decode().split()
        number, head = merged_pr(sha, parents, items(f'commits/{sha}/pulls'))

        def verify_fallback():
            if len(parents) == 1:
                require(self.fetch(f'refs/pull/{number}/head') == head, 'PR head changed')
            trees = self.git('rev-parse', sha + '^{tree}', head + '^{tree}').splitlines()
            require(len(trees) == 2 and trees[0] == trees[1], 'Release tree differs from PR-head CI')

        errors = ci_problems(sha, head, verify_fallback)
        errors += reviews(items(f'issues/{number}/comments') + items(f'pulls/{number}/reviews'), head)
        require(not errors, f"Estimator PR {number} — " + ', '.join(errors))
        if base not in history:
            return None  # Unknown baseline: require every hands-on platform.
        require(history.index(base) > history.index(sha), 'Expected a forward release')
        return self.git('diff', '--no-renames', '--name-only', '-z', base, sha, '--').decode().split('\0')[:-1]

def decide(s, changed):
    missing = [p for p in INSTALLERS if p not in s['records'] and
               (changed is None or any(CHECK['touched'](path, p) for path in changed))]
    if missing:
        tag = s['pins']['tag']
        details = '\n'.join(f"- {p} — {INSTALLERS[p]} — SHA-256 `{s['installers'][p]}`" for p in missing)
        raise Blocked(f"Waiting on Tim's hands-on test: {tag}\n\nAdd fresh-install proof under `e2e/{tag}/` "
                      f"following `e2e/README.md`.\n\n{details}")

def gate():
    require(sys.argv[1:] in ([], ['--decide']), 'Unknown gate mode')
    deciding = bool(sys.argv[1:])
    s = json.loads(env['SNAPSHOT']) if deciding else dict(base=None, pins=dict(commit=env['COMMIT']))
    history = History(Path(env['RUNNER_TEMP']) / 'private')
    tip = history.pin()
    changed = history.verify(s['base'], s['pins']['commit'], tip)
    require(history.current_tip() == tip, 'Estimator moved during checks')
    if deciding:
        decide(s, changed)
    else:
        output('at', int(time.time()))


if __name__ == '__main__':
    sys.exit(main(gate))
