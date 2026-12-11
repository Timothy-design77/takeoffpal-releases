"""Ship requires a fresh, customer-style E2E record for the exact installer on every desktop platform.

  python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <records dir>
  python -I check-e2e-record.py <tree hash of site/> web - <changed-paths file> e2e   (Estimator's site PRs)

The web gate remains change-scoped. Exit 0 for a passing record (or no relevant web change);
exit 1 with one line per problem otherwise."""
import fnmatch
import hashlib
import json
import sys
from pathlib import Path

WEB_FRONTEND = ['site/*.html', 'site/*.css', 'site/site.js', 'site/assets/', 'site/vercel.json', 'site/.vercelignore',
                'site/api/_pages.py', 'site/api/_signup_page.py', 'site/api/register.py', 'site/api/_microcopy.json']
STEPS = ['download', 'install', 'open', 'sign_in', 'sign_in_return', 'paste_right_click', 'library_ready',
         'folder_access', 'folder_denied_recovery', 'plan_upload', 'plan_drop', 'estimate_review', 'save_reopen', 'export']
WEB_STEPS = ['open_preview', 'sign_up', 'accept_terms', 'download']


def web_touched(path):
    return any(path.startswith(p) if p.endswith('/') else fnmatch.fnmatchcase(path, p) for p in WEB_FRONTEND)


def problems(tag, platform, installer, records):
    record_path = records / tag / f'{platform}.json'
    if record_path.is_symlink() or record_path.parent.is_symlink():
        return [f'{record_path} is a link, not this release\'s own record']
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
        file = step.get('screenshot')  # a plain file of this release's own folder, never a path out of it or a link
        shot = record_path.parent / file if isinstance(file, str) and file.strip() and Path(file).name == file and '\\' not in file else None
        if shot is None or shot.is_symlink() or not shot.is_file() or shot.stat().st_size == 0:
            out.append(f'step {name} screenshot {file!r} is missing, empty or not a file in {record_path.parent}')
    return out


def main():
    tag, platform, installer, *rest = sys.argv[1:]
    if platform == 'web':
        changed_file, records = rest
        changed = Path(changed_file).read_text(encoding='utf-8').splitlines()
        if changed != ['ALL'] and not any(web_touched(p) for p in changed):
            print('no front-end change for web, record not required')
            return 0
    else:
        [records] = rest
    found = problems(tag, platform, installer, Path(records))
    for line in found:
        print(f'::error::E2E record ({platform}): {line}')
    if not found:
        print(f'E2E record for {platform} {tag}: fresh install passed every step')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
