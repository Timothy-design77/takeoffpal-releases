"""Ship's fresh-install E2E gate: each desktop build needs a passing record of a real person
installing this exact installer on a fresh machine and using it as a customer would (e2e/README.md).

  python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <changed-paths file> <records dir>
  python -I check-e2e-record.py <tree hash of site/> web - <changed-paths file> e2e   (Estimator's site PRs)

The changed-paths file lists the Estimator paths changed since the last Latest release (or by the site PR), one per
line, or just ALL when that range is unknown (fail closed: every platform is touched). Exit 0: no web front-end change for a web check, or
a complete passing record; exit 1 with one line per problem otherwise."""
import fnmatch
import hashlib
import json
import re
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
FLOW = ['chat_start', 'retry_start', 'copy_paste', 'bug_report', 'single_instance']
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
    required = WEB_STEPS
    if platform != 'web':
        previous = record.get('upgrade_from')
        if (not isinstance(previous, str) or not re.fullmatch(r'\d+\.\d+\.\d+', previous)
                or previous == tag.removeprefix('v') or tag == 'v5.2.1' and previous != '5.2.0'):
            out.append('upgrade_from must name the previous installed version')
        flow = FLOW + (['wheel_trackpad'] if platform == 'macos' else [])
        required = STEPS + flow + ['upgrade_' + name for name in flow]
    receipts = set()
    screenshots = set()
    for name in required:
        step = steps.get(name)
        if not isinstance(step, dict):
            out.append(f'step {name} is missing')
            continue
        if step.get('result') != 'pass':
            out.append(f'step {name} result is {step.get("result")!r}, not "pass"')
        if name in ('bug_report', 'upgrade_bug_report'):
            receipt = step.get('report_id')
            if not isinstance(receipt, str) or not re.fullmatch('[0-9a-f]{32}', receipt) or receipt in receipts:
                out.append(f'step {name} needs its own server report_id shown on this installer')
            else:
                receipts.add(receipt)
        shot = record_path.parent / str(step.get('screenshot') or '?')
        if platform != 'web':
            if shot.resolve() in screenshots:
                out.append(f'step {name} reused screenshot {shot}')
            screenshots.add(shot.resolve())
        if not shot.is_file() or shot.stat().st_size == 0:
            out.append(f'step {name} screenshot {shot} is missing or empty')
    return out


def main():
    tag, platform, installer, changed_file, records = sys.argv[1:]
    changed = Path(changed_file).read_text(encoding='utf-8').splitlines()
    if platform == 'web' and changed != ['ALL'] and not any(touched(p, platform) for p in changed):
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
