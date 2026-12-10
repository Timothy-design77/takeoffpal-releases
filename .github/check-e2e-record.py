"""Ship's fresh-install E2E gate: a front-end change publishes on a platform only with a passing record of a real person
installing this exact installer on a fresh machine and using it as a customer would (e2e/README.md).

  python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <changed-paths file> <records dir>

The changed-paths file lists the Estimator paths changed since the last Latest release, one per line, or just ALL
when that range is unknown (fail closed: every platform is touched). Exit 0: no front-end change for this platform, or
a complete passing record; exit 1 with one line per problem otherwise."""
import fnmatch
import hashlib
import json
import re
import sys
from pathlib import Path

SHARED = ['frontend/', 'src/estimator/application/', 'ship/launch.py']
FRONTEND = {  # Estimator paths a customer sees on each platform; a trailing / is a folder
    'windows': SHARED + ['ship/windows/', 'scripts/install_windows_app.ps1', 'scripts/*windows*',
                'requirements.lock'],
    'macos': SHARED + ['ship/mac/', 'ship/unix/', 'scripts/build_unix_beta.py', 'scripts/mac_*',
              'requirements-macos*.lock'],
    'linux': SHARED + ['ship/unix/', 'scripts/build_unix_beta.py', 'scripts/linux_*', 'requirements.lock'],
}
STEPS = ['download', 'install', 'open', 'sign_in', 'paste_right_click', 'plan_upload', 'save_reopen']


def touched(path, platform):
    return any(path.startswith(p) if p.endswith('/') else fnmatch.fnmatchcase(path, p) for p in FRONTEND[platform])


def problems(tag, platform, installer, records):
    record_path = records / tag / f'{platform}.json'
    try:
        record = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        return [f'no readable E2E record {record_path} ({e.__class__.__name__}): a real person must install this '
                f'{platform} build fresh and record it (e2e/README.md)']
    if not isinstance(record, dict):
        return [f'{record_path} is not a JSON object']
    sha = hashlib.sha256(Path(installer).read_bytes()).hexdigest()
    out = []
    if str(record.get('installer_sha256', '')).lower() != sha:
        out.append(f'installer_sha256 is {record.get("installer_sha256")!r}, not this installer\'s {sha}')
    if record.get('fresh_install') is not True:
        out.append('fresh_install is not true')
    if record.get('used_workarounds') is not False:
        out.append('used_workarounds is not false (a Terminal command, xattr, right-click Open or any untold setting)')
    if record.get('result') != 'pass':
        out.append(f'result is {record.get("result")!r}, not "pass"')
    for field in ('machine', 'tester'):
        if not isinstance(record.get(field), str) or not record[field].strip():
            out.append(f'{field} is missing')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(record.get('date'))):
        out.append(f'date is {record.get("date")!r}, not YYYY-MM-DD')
    steps = record.get('steps') if isinstance(record.get('steps'), dict) else {}
    for name in STEPS:
        step = steps.get(name)
        if not isinstance(step, dict):
            out.append(f'step {name} is missing')
            continue
        if step.get('result') != 'pass':
            out.append(f'step {name} result is {step.get("result")!r}, not "pass"')
        name_ok = isinstance(step.get('screenshot'), str) and re.fullmatch(r'[\w.-]+\.(png|jpg)', step['screenshot'])
        shot = record_path.parent / (step['screenshot'] if name_ok else '?')
        if not name_ok or not shot.is_file() or shot.stat().st_size == 0:
            out.append(f'step {name} screenshot {shot} is missing or empty')
    return out


def main():
    tag, platform, installer, changed_file, records = sys.argv[1:]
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
