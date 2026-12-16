"""Ship and Pre-release E2E gate: every desktop build requires independent fresh-install,
upgrade, real AI takeoff, bug-report receipt, and rollback proof tied to the exact installer
hash and Estimator commit (e2e/README.md).

  python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <changed-paths file> <records dir> [--commit SHA] [--previous-tag TAG] [--summary MD]
  python -I .github/check-e2e-record.py <tree hash of site/> web - <changed-paths file> e2e

Desktop releases always require a passing record per platform (never skipped on path filters).
Web PRs remain change-scoped on WEB_FRONTEND. Exit 0 on pass; exit 1 with one line per problem."""
import argparse
import fnmatch
import hashlib
import json
import re
import sys
from pathlib import Path

WEB_FRONTEND = [
    'site/*.html', 'site/*.css', 'site/site.js', 'site/assets/', 'site/vercel.json',
    'site/.vercelignore', 'site/api/_pages.py', 'site/api/_signup_page.py',
    'site/api/register.py', 'site/api/_microcopy.json',
]
WEB_STEPS = ['open_preview', 'sign_up', 'accept_terms', 'download']
DESKTOP_STEPS = [
    'download',
    'install_open',
    'unlock_and_signin',
    'mixed_takeoff',
    'failed_start_retry',
    'copy_paste',
    'bug_report',
    'save_quit_reopen',
    'upgrade_from_previous',
    'rollback',
]
MAC_EXTRA_STEPS = ['wheel_trackpad']

HEX32 = re.compile(r'^[0-9a-f]{32}$')
HEX40 = re.compile(r'^[0-9a-f]{40}$')
SEMVER = re.compile(r'^\d+\.\d+\.\d+$')
ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
HOSTED_CI_MARKERS = (
    'github-actions', 'github actions', 'ubuntu-latest', 'windows-latest',
    'macos-15', 'macos-latest', 'hosted runner', 'build.yml', 'install-test.yml',
)


def web_touched(path: str) -> bool:
    return any(path.startswith(p) if p.endswith('/') else fnmatch.fnmatchcase(path, p) for p in WEB_FRONTEND)


def is_valid_image(data: bytes) -> bool:
    if len(data) < 12:
        return False
    return (
        data.startswith(b'\x89PNG\r\n\x1a\n')
        or data.startswith(b'\xff\xd8\xff')
        or (data[:4] == b'RIFF' and data[8:12] == b'WEBP')
    )


def has_hosted_marker(value: str) -> bool:
    low = value.lower()
    return any(marker in low for marker in HOSTED_CI_MARKERS)


def plain_screenshot(folder: Path, value) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    if '\\' in value or '/' in value or Path(value).name != value:
        return None
    shot = folder / value
    if shot.is_symlink() or not shot.is_file():
        return None
    return shot


def problems(
    tag: str,
    platform: str,
    installer: str,
    records: Path,
    *,
    expected_commit: str | None = None,
    previous_tag: str | None = None,
) -> tuple[list[str], dict | None]:
    record_path = records / tag / f'{platform}.json'
    if record_path.parent.is_symlink() or record_path.is_symlink():
        return [f'{record_path} is a symlink, not this release\'s own record'], None
    try:
        record = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        return [
            f'no readable E2E record {record_path} ({e.__class__.__name__}): '
            f'an independent test agent must test this {platform} build and record it (e2e/README.md)'
        ], None
    if not isinstance(record, dict):
        return [f'{record_path} is not a JSON object'], None

    out: list[str] = []
    if platform == 'web':
        if not str(record.get('preview_url', '')).startswith('https://'):
            out.append('preview_url is missing (the deployed Vercel preview of this PR)')
    else:
        sha = hashlib.sha256(Path(installer).read_bytes()).hexdigest()
        if str(record.get('installer_sha256', '')).lower() != sha:
            out.append(f'installer_sha256 is {record.get("installer_sha256")!r}, not this installer\'s {sha}')
        commit = record.get('estimator_commit')
        if not isinstance(commit, str) or not HEX40.fullmatch(commit):
            out.append('estimator_commit must be the 40-character lowercase Estimator commit SHA')
        elif expected_commit and commit != expected_commit:
            out.append(f'estimator_commit is {commit!r}, not this build\'s {expected_commit}')
        previous = record.get('previous_version')
        if not isinstance(previous, str) or not SEMVER.fullmatch(previous) or previous == tag.removeprefix('v'):
            out.append('previous_version must name the previous public version (X.Y.Z, different from this tag)')
        elif previous_tag and SEMVER.fullmatch(previous_tag.removeprefix('v')) and previous != previous_tag.removeprefix('v'):
            out.append(f'previous_version is {previous!r}, not the current Latest {previous_tag.removeprefix("v")!r}')

    if record.get('fresh_install') is not True:
        out.append('fresh_install is not true')
    if record.get('used_workarounds') is not False:
        out.append('used_workarounds is not false (no Terminal commands, xattr, right-click Open or untold settings)')
    if record.get('result') != 'pass':
        out.append(f'result is {record.get("result")!r}, not "pass"')

    required_meta = ('machine', 'tester', 'date') if platform == 'web' else ('builder', 'tester', 'machine', 'date')
    for field in required_meta:
        val = record.get(field)
        if not isinstance(val, str) or not val.strip():
            out.append(f'{field} is missing')

    if platform != 'web':
        date_val = record.get('date')
        if isinstance(date_val, str) and date_val.strip() and not ISO_DATE.fullmatch(date_val.strip()):
            out.append(f'date must be YYYY-MM-DD, not {date_val!r}')
        builder = record.get('builder')
        tester = record.get('tester')
        machine = record.get('machine')
        if isinstance(builder, str) and isinstance(tester, str) and builder.strip() and tester.strip():
            if builder.strip().lower() == tester.strip().lower():
                out.append('airgap violation: builder and tester must be separate agents/identities')
        for field_name, val in (('tester', tester), ('machine', machine)):
            if isinstance(val, str) and has_hosted_marker(val):
                out.append(f'airgap violation: {field_name} cannot be a hosted CI or build runner ({val!r})')

    steps = record.get('steps') if isinstance(record.get('steps'), dict) else {}
    if platform == 'web':
        required_steps = WEB_STEPS
    else:
        required_steps = DESKTOP_STEPS + (MAC_EXTRA_STEPS if platform == 'macos' else [])

    seen_paths: set[Path] = set()
    seen_hashes: set[str] = set()
    receipts: set[str] = set()

    for name in required_steps:
        step = steps.get(name)
        if not isinstance(step, dict):
            out.append(f'step {name} is missing')
            continue
        if step.get('result') != 'pass':
            out.append(f'step {name} result is {step.get("result")!r}, not "pass"')

        file_val = step.get('screenshot')
        shot = plain_screenshot(record_path.parent, file_val)
        if shot is None:
            out.append(f'step {name} screenshot {file_val!r} is missing, a symlink, or outside {record_path.parent}')
        else:
            raw = shot.read_bytes()
            if len(raw) == 0:
                out.append(f'step {name} screenshot {shot} is empty')
            elif platform != 'web':
                if not is_valid_image(raw):
                    out.append(f'step {name} screenshot {file_val!r} is not a valid PNG, JPEG, or WebP image')
                resolved = shot.resolve()
                digest = hashlib.sha256(raw).hexdigest()
                if resolved in seen_paths:
                    out.append(f'step {name} reused screenshot file {file_val!r}')
                if digest in seen_hashes:
                    out.append(f'step {name} reused identical screenshot image bytes ({file_val!r})')
                seen_paths.add(resolved)
                seen_hashes.add(digest)

        if platform == 'web':
            continue

        if name == 'unlock_and_signin':
            provider = step.get('ai_provider')
            if not isinstance(provider, str) or not provider.strip():
                out.append('step unlock_and_signin must record non-empty ai_provider (license unlock alone is insufficient)')
        elif name == 'mixed_takeoff':
            if step.get('mixed_trade_pdf') is not True:
                out.append('step mixed_takeoff must set mixed_trade_pdf: true')
            if step.get('non_e_sheet_included') is not True:
                out.append('step mixed_takeoff must set non_e_sheet_included: true (verify non-E sheets are not skipped)')
            sheets_total = step.get('sheets_total')
            if type(sheets_total) is not int or sheets_total < 2:
                out.append('step mixed_takeoff must record integer sheets_total >= 2')
            marks = step.get('ai_marks_placed')
            if type(marks) is not int or marks < 1:
                out.append('step mixed_takeoff must record integer ai_marks_placed >= 1 from a real AI takeoff')
        elif name in ('bug_report', 'upgrade_from_previous'):
            receipt = step.get('report_id')
            if not isinstance(receipt, str) or not HEX32.fullmatch(receipt):
                out.append(f'step {name} must record a 32-hex server report_id')
            elif receipt in receipts:
                out.append(f'step {name} reused server report_id {receipt!r}; fresh and upgrade need distinct receipts')
            else:
                receipts.add(receipt)

    return out, record


def write_summary(path: Path, tag: str, platform: str, record: dict) -> None:
    steps = record.get('steps') or {}
    takeoff = steps.get('mixed_takeoff') or {}
    lines = [
        f'### {platform} ({tag}) — PASS',
        '',
        f"- **Installer SHA-256:** `{record.get('installer_sha256', '')}`",
        f"- **Estimator commit:** `{record.get('estimator_commit', '')}`",
        f"- **Builder -> Tester (airgapped):** `{record.get('builder')}` -> `{record.get('tester')}` on `{record.get('machine')}` ({record.get('date')})",
        f"- **Upgraded from & rolled back to:** `{record.get('previous_version')}`",
        f"- **AI provider & mixed takeoff:** `{steps.get('unlock_and_signin', {}).get('ai_provider')}` · "
        f"{takeoff.get('sheets_total')} sheets · {takeoff.get('ai_marks_placed')} AI marks",
        f"- **Server bug-report receipts:** fresh `{steps.get('bug_report', {}).get('report_id')}` · "
        f"upgrade `{steps.get('upgrade_from_previous', {}).get('report_id')}`",
        '',
        '| Step | Result | Screenshot |',
        '|---|---|---|',
    ]
    required_steps = DESKTOP_STEPS + (MAC_EXTRA_STEPS if platform == 'macos' else [])
    for name in required_steps:
        step = steps.get(name) or {}
        shot = step.get('screenshot', '')
        lines.append(f'| `{name}` | {step.get("result")} | `e2e/{tag}/{shot}` |')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('tag')
    parser.add_argument('platform', choices=('windows', 'macos', 'linux', 'web'))
    parser.add_argument('installer')
    parser.add_argument('changed_file')
    parser.add_argument('records')
    parser.add_argument('--commit', default='', help='Expected 40-hex Estimator source_commit from build-manifest.json')
    parser.add_argument('--previous-tag', default='', help='Current public Latest tag (vX.Y.Z) to match previous_version')
    parser.add_argument('--summary', default='', help='Optional path to write a Markdown review summary on PASS')
    args = parser.parse_args(argv)

    if args.platform == 'web':
        changed = Path(args.changed_file).read_text(encoding='utf-8').splitlines()
        if changed != ['ALL'] and not any(web_touched(p) for p in changed):
            print('no front-end change for web, record not required')
            return 0

    found, record = problems(
        args.tag,
        args.platform,
        args.installer,
        Path(args.records),
        expected_commit=args.commit or None,
        previous_tag=args.previous_tag or None,
    )
    for line in found:
        print(f'::error::E2E record ({args.platform}): {line}')
    if not found:
        if args.summary and args.platform != 'web' and record is not None:
            write_summary(Path(args.summary), args.tag, args.platform, record)
        print(f'E2E record for {args.platform} {args.tag}: passed every required check')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
