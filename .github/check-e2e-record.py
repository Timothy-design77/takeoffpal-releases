"""Ship's fresh-install E2E gate: a front-end change publishes on a platform only with a passing record of a real person
installing this exact installer on a fresh machine and using it as a customer would (e2e/README.md).

  python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <changed-paths file> <records dir>
  python -I check-e2e-record.py <tree hash of site/> web - <changed-paths file> e2e   (Estimator's site PRs)

The changed-paths file lists the Estimator paths changed since the last Latest release (or by the site PR), one per
line, or just ALL when that range is unknown (fail closed: every platform is touched). Exit 0: no front-end change for this platform, or
a complete passing record; exit 1 with one line per problem otherwise."""
import fnmatch
import hashlib
import json
import sys
from pathlib import Path

SHARED = ['frontend/', 'src/estimator/application/', 'ship/launch.py']
FRONTEND = {  # Estimator paths a customer sees on each platform; a trailing / is a folder
    'windows': SHARED + ['ship/windows/', 'scripts/*windows*', 'requirements.lock'],
    'macos': SHARED + ['ship/mac/', 'ship/unix/', 'scripts/build_unix_beta.py', 'scripts/mac_*',
              'requirements-macos*.lock'],
    'linux': SHARED + ['ship/unix/', 'scripts/build_unix_beta.py', 'scripts/linux_*', 'requirements.lock'],
    # takeoffpal.com: its pages, styles, script, images and routes, and the API files that render customer pages and text
    'web': ['site/*.html', 'site/*.css', 'site/site.js', 'site/assets/', 'site/vercel.json', 'site/.vercelignore',
            'site/api/_pages.py', 'site/api/_signup_page.py', 'site/api/register.py', 'site/api/_microcopy.json'],
}
STEPS = ['download', 'install', 'open', 'sign_in', 'paste_right_click', 'plan_upload', 'save_reopen']
WEB_STEPS = ['open_preview', 'sign_up', 'accept_terms', 'download']


def touched(path, platform):
    return any(path.startswith(p) if p.endswith('/') else fnmatch.fnmatchcase(path, p) for p in FRONTEND[platform])


def problems(tag, platform, installer, records):
    record_path = records / tag / f'{platform}.json'
    try:
        record = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        return [f'no readable E2E record {record_path} ({e.__class__.__name__}): a real person must test this '
                f'{platform} build fresh and record it (takeoffpal-releases e2e/README.md)']
    if not isinstance(record, dict):
        return [f'{record_path} is not a JSON object']
    out = []
    if platform == 'web':  # the record's folder names the site tree it covers; the preview is where it ran
        if not str(record.get('preview_url', '')).startswith('https://'):
            out.append('preview_url is missing (the deployed Vercel preview of this PR)')
    else:
        sha = hashlib.sha256(Path(installer).read_bytes()).hexdigest()
        if str(record.get('installer_sha256', '')).lower() != sha:
            out.append(f'installer_sha256 is {record.get("installer_sha256")!r}, not this installer\'s {sha}')
    if record.get('fresh_install') is not True:
        out.append('fresh_install is not true')
    if record.get('used_workarounds') is not False:
        out.append('used_workarounds is not false (a Terminal command, xattr, right-click Open or any untold setting)')
    if record.get('result') != 'pass':
        out.append(f'result is {record.get("result")!r}, not "pass"')
    for field in ('machine', 'tester', 'date'):
        if not isinstance(record.get(field), str) or not record[field].strip():
            out.append(f'{field} is missing')
    steps = record.get('steps') if isinstance(record.get('steps'), dict) else {}
    for name in WEB_STEPS if platform == 'web' else STEPS:
        step = steps.get(name)
        if not isinstance(step, dict):
            out.append(f'step {name} is missing')
            continue
        if step.get('result') != 'pass':
            out.append(f'step {name} result is {step.get("result")!r}, not "pass"')
        shot = record_path.parent / str(step.get('screenshot') or '?')
        if not shot.is_file() or shot.stat().st_size == 0:
            out.append(f'step {name} screenshot {shot} is missing or empty')
    return out


def cut_check(tag):
    """Front-end cut check gate (Tim, Dec 18 2026 12:50 and 12:51 PM CT): every desktop release needs its proposal-only
    cut-check report, cut-check/<tag>/cut-check.json and cut-check.md, for this build's Estimator commit. Unclear items
    are listed for Tim and never block. Missing or invalid report: exit 1."""
    import importlib.util
    import os
    spec = importlib.util.spec_from_file_location('check_cut_check', Path(__file__).resolve().parent / 'check_cut_check.py')
    check_cut_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_cut_check)
    for stream in (sys.stdout, sys.stderr):  # Windows legs: redirected stdout is cp1252, unclear items may not be
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    temp = Path(os.environ.get('RUNNER_TEMP') or '.')
    commit_file = temp / 'verified' / 'commit'
    try:
        commit = commit_file.read_text(encoding='utf-8').strip() if commit_file.is_file() else ''
    except (OSError, UnicodeError):
        commit = ''
    os.environ['CUT_CHECK_SHIP'] = '1'  # Ship must know the previous Latest's Estimator commit (fail closed)
    return check_cut_check.main([tag, commit, 'cut-check'])


def main():
    tag, platform, installer, changed_file, records = sys.argv[1:]
    if platform != 'web' and cut_check(tag):
        return 1
    changed = Path(changed_file).read_text(encoding='utf-8').splitlines()
    if changed != ['ALL'] and not any(touched(p, platform) for p in changed):
        print(f'no front-end change for {platform}, record not required')
        return 0
    found = problems(tag, platform, installer, Path(records))
    for line in found:
        print(f'::error::E2E record ({platform}): {line}')
    if not found:
        print(f'E2E record for {platform} {tag}: fresh install passed every step')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
