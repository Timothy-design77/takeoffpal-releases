"""Read private git objects and REST metadata. Never check out or execute Estimator code.

The verdict, classification and proof rules follow #1289 at fc2d57ae. A policy
change requires reviewing the reader here before it can authorize a dispatch.
"""
import hashlib
import io
import json
import re
from pathlib import Path

from release_common import SHA, Blocked, require, run

POLICY = '.github/tier-policy.json'
POLICY_SHA256 = '55af8c5126efee0e84984e048c1b04105aff0c8e7256ac1754bc964ece9a8fae'
LINE = 'combo/v5.2.0'
REPO = 'Timothy-design77/Estimator'
REQUIRED = {'repository-ci', 'frontend-ci', 'change-form', 'windows-installer-ci'}
TRUSTED = {'Timothy-design77', 'bentelega2020'}
ALIASES = {
    'astra': ('astra', 'astra 6.3', 'astra 6.3 xhigh'),
    'security': ('security review', 'security-review'),
    'neon': ('neon', 'gemini 4 neon', 'gemini 4 neon xhigh'),
    'codex': ('codex',),
}
FULL_STEPS = ('full_takeoff_large_public_plan_set', 'bid_export_locked_totals', 'save_reopen',
              'update_from_current_release_data_preserved', 'license_and_updater')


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


def ci_problems(merge, head, required=REQUIRED):
    runs = checks(merge)
    errors = []
    commits = [merge]
    if not runs and head != merge:
        runs = checks(head)
        commits.append(head)
    for sha in commits:
        # Commit statuses are newest first. A merge status still counts on fallback.
        latest = {}
        for status in items(f'commits/{sha}/statuses'):
            latest.setdefault(status['context'], status['state'])
        if any(state != 'success' for state in latest.values()):
            where = 'merge' if sha == merge else 'PR head'
            errors.append(f'CI commit status failed or pending on {where}')
    if any(r['status'] != 'completed' or r['conclusion'] not in ('success', 'skipped', 'neutral') for r in runs):
        errors.append('CI check failed or unfinished')
    actions = [row for row in runs if (row.get('app') or {}).get('slug') == 'github-actions']
    passed = {row['name'] for row in actions if row['status'] == 'completed' and row['conclusion'] == 'success'}
    passed -= {row['name'] for row in actions if row['conclusion'] != 'success'}
    if set(required) - passed:
        errors.append('CI missing or unsuccessful: ' + ', '.join(sorted(set(required) - passed)))
    return errors


def reviews(comments, head, required=None):
    events = sorted((c.get('submitted_at') or c.get('created_at') or '', c.get('body') or '')
                    for c in comments if c.get('state') != 'DISMISSED'
                    and (c.get('user') or {}).get('login') in TRUSTED)
    latest = {}
    for i, (when, body) in enumerate(events):
        for j, line in enumerate(body.splitlines()):
            m = re.fullmatch(r'\s*(@?[A-Za-z0-9 ./_-]+?)\s+on\s+([0-9a-f]{40})\s*:\s*VERDICT:\s*([A-Z_]+)\s*', line)
            if not m or m[2] != head:
                continue
            for name, aliases in ALIASES.items():
                if m[1].strip().lower().lstrip('@') in aliases:
                    require(when, 'Review time missing')
                    # Equal timestamps on separate comments cannot establish order.
                    if name in latest and latest[name][0] == when and latest[name][1] != i:
                        require(latest[name][3] == m[3], 'Ambiguous review order')
                    latest[name] = when, i, j, m[3]
    if required is None:
        # Before tier policy, either reviewer can do the first review.
        if not any(latest.get(who, [None])[-1] == 'PASS' for who in ('astra', 'codex')):
            return ['Missing Astra or Codex PASS']
        required = ['neon']
    missing = [name for name in required if name not in latest or latest[name][3] != 'PASS']
    if missing:
        return ['Review PASS missing — ' + ', '.join(missing)]
    if 'neon' not in required:
        return []
    neon = latest['neon']
    if any(name != 'neon' and v[3] == 'PASS' and (v[0] > neon[0] or
           (v[0] == neon[0] and (v[1] != neon[1] or v[2] >= neon[2]))) for name, v in latest.items()):
        return ['Neon must pass last']
    return []


def valid_proof(rec, head, evidence_only, read, kind):
    """Full record on the exact PR tree, allowing proof-only follow-up commits."""
    from PIL import Image

    tested = rec.get('head_sha')
    if not isinstance(tested, str) or not SHA.fullmatch(tested) or (tested != head and not evidence_only(tested)):
        return False

    seen = set()
    formats = ('PNG', 'JPEG', 'WEBP')

    def image(name):
        if (not isinstance(name, str) or not name.lower().endswith(('.png', '.jpg', '.jpeg', '.webp'))
                or any(p in ('', '.', '..') for p in name.split('/'))):
            return False
        raw = read(name)
        if not raw or len(raw) < 1024:
            return False
        try:
            with Image.open(io.BytesIO(raw), formats=formats) as shot:
                shot.verify()
            with Image.open(io.BytesIO(raw), formats=formats) as shot:
                # Compare decoded pixels so renaming or re-encoding a shot cannot reuse it.
                key = shot.size, hashlib.sha256(shot.convert('RGBA').tobytes()).digest()
                for frame in range(1, getattr(shot, 'n_frames', 1)):
                    shot.seek(frame)
                    shot.load()
        except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
            return False
        if key in seen:
            return False
        seen.add(key)
        return True

    def passed(step):
        if not isinstance(step, dict) or step.get('result') != 'pass':
            return False
        shots = step.get('screenshots') or [step.get('screenshot')]
        return isinstance(shots, list) and all(map(image, shots))

    if kind == 'light':
        return rec.get('result') == 'pass' and all(passed(rec.get('steps', {}).get(s)) for s in
            ('build', 'install_windows', 'sample_takeoff', 'bid_export', 'save_reopen'))
    if kind != 'full':
        return False
    build = rec.get('build')
    if rec.get('result') != 'pass' or rec.get('public_data_only') is not True or not rec.get('plan_set') or not passed(build):
        return False
    built = build.get('installer_sha256')
    if not isinstance(built, dict):
        return False
    for platform in ('windows', 'macos', 'linux'):
        p = rec.get('platforms', {}).get(platform, {})
        digest = p.get('installer_sha256', '')
        if (p.get('clean_machine') is not True or not p.get('machine') or not isinstance(digest, str)
                or not re.fullmatch('[0-9a-f]{64}', digest) or built.get(platform) != digest
                or not all(passed(p.get('steps', {}).get(s)) for s in ('installer_download', 'fresh_install', 'open'))):
            return False
    steps = rec.get('steps', {})
    update = steps.get('update_from_current_release_data_preserved', {})
    return (all(passed(steps.get(s)) for s in FULL_STEPS)
            and steps['bid_export_locked_totals'].get('locked_totals_match') is True
            and update.get('data_preserved') is True and bool(update.get('from_release')))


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

    def fetch(self, ref, *options):
        self.git('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
                 'fetch', '-q', '--no-tags', *options, f'https://github.com/{REPO}.git', ref)

    def pin(self):
        self.path.mkdir()
        self.git('init', '--bare', '-q')
        self.fetch('refs/heads/' + LINE)
        return self.git('rev-parse', 'FETCH_HEAD').decode().strip()

    def current_tip(self):
        return json.loads(run('gh', 'api', f'repos/{REPO}/git/ref/heads/{LINE}'))['object']['sha']

    def changes(self, start, end):
        parts = self.git('diff', '--name-status', '--no-renames', '-z', start, end, '--').decode().split('\0')[:-1]
        return [(parts[i][0], parts[i + 1]) for i in range(0, len(parts), 2)]

    def release_range(self, base, sha, tip):
        history = self.git('rev-list', '--first-parent', tip).decode().splitlines()
        require(sha in history, 'Draft commit is not on combo/v5.2.0')
        require(base in history and history.index(base) > history.index(sha),
                'Latest baseline missing or release range is not forward')
        return history[history.index(sha):history.index(base)]

    def policy(self, ref):
        if not self.git('ls-tree', ref, '--', POLICY):
            return None
        raw = self.git('show', f'{ref}:{POLICY}')
        require(hashlib.sha256(raw).hexdigest() == POLICY_SHA256, 'Unsupported tier policy revision')
        return json.loads(raw)

    def proof(self, number, head, kind):
        def evidence_only(tested):
            self.git('merge-base', '--is-ancestor', tested, head)
            changes = self.changes(tested, head)
            return changes and all(p.startswith('e2e/tier-gate/') for _, p in changes)

        def read(name):
            return self.git('show', f'{head}:e2e/tier-gate/pr-{number}/{name}')

        try:
            raw = read('light.json' if kind == 'light' else 'record.json')
            return valid_proof(json.loads(raw), head, evidence_only, read, kind)
        except (Blocked, ValueError, TypeError, AttributeError):
            return False

    def check_pr(self, sha, candidate, active):
        parents = self.git('show', '-s', '--format=%P', sha).decode().split()
        pulls = items(f'commits/{sha}/pulls')
        number, head = merged_pr(sha, parents, pulls)
        pr, = [p for p in pulls if p['number'] == number]
        comments = items(f'issues/{number}/comments') + items(f'pulls/{number}/reviews')
        # Release CI always includes Windows. The policy's per-PR requirements
        # apply only to PRs whose base already had that policy at merge time.
        errors = ci_problems(sha, head) if candidate else []
        policy = self.policy(parents[0])
        if not policy:
            errors += reviews(comments, head)
        else:
            require(active, 'Tier policy disappeared from the release line')
            if len(parents) == 1:
                self.fetch(head, '--no-write-fetch-head')
            base = self.git('merge-base', parents[0], head).decode().strip()
            changes = self.changes(base, head)
            require(changes, 'Empty PR change list')
            tier, _, approval = classify(policy, changes, pr['body'], [label['name'] for label in pr['labels']])
            gates = policy['gates'][tier]
            errors += ci_problems(head, head, gates['ci'])
            errors += reviews(comments, head, gates['reviews'])
            if gates['e2e'] != 'none' and not self.proof(number, head, gates['e2e']):
                errors.append(f"{tier} PR test record missing or invalid")
            if (approval or LINE in policy['tim_yes']['bases']) and not approved(comments, head):
                errors.append('Commit-specific PR approval missing')
        require(not errors, f"Estimator PR {number} — " + ', '.join(errors))

    def verify(self, base, sha, tip):
        commits = self.release_range(base, sha, tip)
        active = self.policy(tip)
        for commit in commits:
            self.check_pr(commit, commit == sha, active)
        return [p for _, p in self.changes(base, sha)]


def approved(comments, head):
    return any(line.strip().lower() == f'tim approved {head}' for c in comments
               if c.get('state') != 'DISMISSED' and (c.get('user') or {}).get('login') in TRUSTED
               for line in (c.get('body') or '').splitlines())


# Match #1289's path globbing (in particular, * doesn't cross directories).
RANK = {'green': 0, 'yellow': 1, 'red': 2}
TIER_LABELS = {'tier:green': 'green', 'tier:yellow': 'yellow', 'tier:red': 'red', 'red-tier': 'red'}


def glob_re(pattern):
    out, i = '', 0
    while i < len(pattern):
        if pattern.startswith('**/', i):
            out, i = out + '(?:.*/)?', i + 3
        elif pattern.startswith('**', i):
            out, i = out + '.*', i + 2
        elif pattern[i] == '*':
            out, i = out + '[^/]*', i + 1
        elif pattern[i] == '?':
            out, i = out + '[^/]', i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r'\Z')


def matches(path, patterns):
    return any(glob_re(p).match(path) for p in patterns)


def file_tier(policy, path, status):
    if matches(path, policy['paths']['red']):
        if matches(path, policy['added_only_green']) and status == 'A':
            return 'green'
        return 'red'
    if matches(path, policy['added_only_green']):
        return 'green' if status == 'A' else 'red'
    if matches(path, policy['paths']['green']):
        return 'green'
    return policy['default_tier']


def form_tier(body):
    body = body or ''
    if re.search(r'\[x\]\s*\U0001F534', body, re.I):
        return 'red'
    if re.search(r'\[x\]\s*\U0001F7E1', body, re.I):
        return 'yellow'
    return 'green'


def classify(policy, changes, body='', labels=()):
    rows = [(status, path, file_tier(policy, path, status)) for status, path in changes]
    tiers = [r[2] for r in rows] + [form_tier(body)]
    tiers += [TIER_LABELS[l.lower()] for l in labels if l.lower() in TIER_LABELS]
    tier = max(tiers or ['green'], key=RANK.get)
    tim_yes = sorted({p for st, p, _ in rows if matches(p, policy['tim_yes']['paths'])}
                     | {p for st, p, _ in rows if st == 'D' and matches(p, policy['tim_yes']['deleted_paths'])})
    return tier, rows, tim_yes
