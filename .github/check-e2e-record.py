"""Ship and Pre-release E2E gate: every desktop build requires independent fresh-install,
upgrade from the actual older Latest, real AI takeoff, confirmed bug-report receipts,
readable screenshots, and rollback proof tied to the exact installer hash and Estimator commit.
Ship additionally requires human-signoff.json bound to the private RC draft and all three final hashes.

  python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <changed-paths file> <records dir> \
    [--commit SHA] [--previous-tag TAG] [--require-previous-tag] \
    [--require-human-signoff --rc-tag rc-vX.Y.Z-N] [--public-summary MD] [--summary MD]
  python -I .github/check-e2e-record.py <tree hash of site/> web - <changed-paths file> e2e

Desktop releases always require a passing record per platform (never skipped on path filters).
Web PRs remain change-scoped on WEB_FRONTEND. Exit 0 on pass; exit 1 with one line per problem."""
from __future__ import annotations

import argparse
from datetime import date, datetime
import fnmatch
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import zlib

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
HEX64 = re.compile(r'^[0-9a-f]{64}$')
SEMVER = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')
RC_TAG_RE = re.compile(r'^rc-v(\d+\.\d+\.\d+)-(\d+)$')
ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
MIN_IMAGE_DIM = 64
HOSTED_CI_MARKERS = (
    'github-actions', 'github actions', 'ubuntu-latest', 'windows-latest',
    'macos-15', 'macos-latest', 'hosted runner', 'build.yml', 'install-test.yml',
)
PNG_COLOR_CHANNELS = {0: (1, (1, 2, 4, 8, 16)), 2: (3, (8, 16)), 3: (1, (1, 2, 4, 8)), 4: (2, (8, 16)), 6: (4, (8, 16))}


def web_touched(path: str) -> bool:
    return any(path.startswith(p) if p.endswith('/') else fnmatch.fnmatchcase(path, p) for p in WEB_FRONTEND)


def parse_semver(text: str) -> tuple[int, int, int] | None:
    m = SEMVER.fullmatch(text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def is_valid_png(data: bytes) -> bool:
    if len(data) < 33 or data[:8] != b'\x89PNG\r\n\x1a\n':
        return False
    pos = 8
    ihdr = None
    idats: list[bytes] = []
    saw_iend = False
    while pos + 12 <= len(data):
        length = struct.unpack('>I', data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        cdata_start = pos + 8
        cdata_end = cdata_start + length
        if cdata_end + 4 > len(data):
            return False
        cdata = data[cdata_start:cdata_end]
        expected_crc = struct.unpack('>I', data[cdata_end:cdata_end + 4])[0]
        if (zlib.crc32(ctype + cdata) & 0xffffffff) != expected_crc:
            return False
        pos = cdata_end + 4
        if ihdr is None:
            if ctype != b'IHDR' or length != 13:
                return False
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack('>IIBBBBB', cdata)
            if width < MIN_IMAGE_DIM or height < MIN_IMAGE_DIM or comp != 0 or flt != 0 or interlace not in (0, 1):
                return False
            spec = PNG_COLOR_CHANNELS.get(color_type)
            if spec is None or bit_depth not in spec[1]:
                return False
            ihdr = (width, height, bit_depth, spec[0], interlace)
        elif ctype == b'IDAT':
            idats.append(cdata)
        elif ctype == b'IEND':
            if length != 0:
                return False
            saw_iend = True
            break
    if ihdr is None or not idats or not saw_iend:
        return False
    try:
        raw = zlib.decompress(b''.join(idats))
    except zlib.error:
        return False
    width, height, bit_depth, channels, interlace = ihdr
    if interlace == 0:
        expected_bytes = height * (1 + (width * channels * bit_depth + 7) // 8)
        return len(raw) == expected_bytes
    return len(raw) >= height


def is_valid_jpeg(data: bytes) -> bool:
    if len(data) < 20 or data[:2] != b'\xff\xd8':
        return False
    pos = 2
    dims = None
    while pos + 2 <= len(data):
        if data[pos] != 0xff:
            return False
        while pos < len(data) and data[pos] == 0xff:
            pos += 1
        if pos >= len(data):
            return False
        marker = data[pos]
        pos += 1
        if marker == 0xd9:
            return False
        if marker == 0x01 or 0xd0 <= marker <= 0xd8:
            continue
        if pos + 2 > len(data):
            return False
        seg_len = struct.unpack('>H', data[pos:pos + 2])[0]
        if seg_len < 2 or pos + seg_len > len(data):
            return False
        seg = data[pos + 2:pos + seg_len]
        if marker in (0xc0, 0xc1, 0xc2, 0xc3) and len(seg) >= 5:
            _prec, height, width = struct.unpack('>BHH', seg[:5])
            dims = (width, height)
        pos += seg_len
        if marker == 0xda:
            return dims is not None and dims[0] >= MIN_IMAGE_DIM and dims[1] >= MIN_IMAGE_DIM and b'\xff\xd9' in data[pos:]
    return False


def is_valid_webp(data: bytes) -> bool:
    if len(data) < 30 or data[:4] != b'RIFF' or data[8:12] != b'WEBP':
        return False
    riff_size = struct.unpack('<I', data[4:8])[0]
    if riff_size + 8 > len(data):
        return False
    chunk = data[12:16]
    if chunk == b'VP8 ' and len(data) >= 30 and data[23:26] == b'\x9d\x01\x2a':
        width = struct.unpack('<H', data[26:28])[0] & 0x3fff
        height = struct.unpack('<H', data[28:30])[0] & 0x3fff
        return width >= MIN_IMAGE_DIM and height >= MIN_IMAGE_DIM
    if chunk == b'VP8L' and len(data) >= 25 and data[20] == 0x2f:
        bits = struct.unpack('<I', data[21:25])[0]
        width = (bits & 0x3fff) + 1
        height = ((bits >> 14) & 0x3fff) + 1
        return width >= MIN_IMAGE_DIM and height >= MIN_IMAGE_DIM
    if chunk == b'VP8X' and len(data) >= 30:
        width = int.from_bytes(data[24:27], 'little') + 1
        height = int.from_bytes(data[27:30], 'little') + 1
        return width >= MIN_IMAGE_DIM and height >= MIN_IMAGE_DIM
    return False


def is_valid_image(data: bytes) -> bool:
    return is_valid_png(data) or is_valid_jpeg(data) or is_valid_webp(data)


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


def parse_utc_timestamp(value) -> datetime | None:
    if not isinstance(value, str) or not value.endswith('Z'):
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None


def check_human_signoff(
    folder: Path,
    tag: str,
    platform: str,
    installer_sha: str,
    expected_commit: str | None,
    rc_tag: str,
    builder: str,
    tester: str,
) -> tuple[list[str], dict | None]:
    errors: list[str] = []
    m = RC_TAG_RE.fullmatch(rc_tag or '')
    if not m or f'v{m.group(1)}' != tag:
        return [f'human sign-off requires a valid rc_tag matching rc-{tag}-<N>, got {rc_tag!r}'], None
    path = folder / 'human-signoff.json'
    if path.is_symlink():
        return [f'{path} is a symlink, not this release\'s own human sign-off'], None
    try:
        signoff = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return [f'no readable human-signoff.json ({exc.__class__.__name__}): human testing of {rc_tag} is required before Ship'], None
    if not isinstance(signoff, dict):
        return [f'{path} is not a JSON object'], None

    if signoff.get('rc_tag') != rc_tag:
        errors.append(f'human-signoff.json rc_tag is {signoff.get("rc_tag")!r}, not {rc_tag!r}')
    commit = signoff.get('estimator_commit')
    if not isinstance(commit, str) or not HEX40.fullmatch(commit):
        errors.append('human-signoff.json estimator_commit must be a 40-char lowercase hex SHA')
    elif expected_commit and commit != expected_commit:
        errors.append(f'human-signoff.json estimator_commit is {commit!r}, not this build\'s {expected_commit!r}')
    hashes = signoff.get('installer_sha256')
    if not isinstance(hashes, dict):
        errors.append('human-signoff.json installer_sha256 must map windows, macos, and linux to their 64-hex SHA-256s')
    else:
        for plat in ('windows', 'macos', 'linux'):
            h = hashes.get(plat)
            if not isinstance(h, str) or not HEX64.fullmatch(h.lower()):
                errors.append(f'human-signoff.json installer_sha256.{plat} is missing or not 64-hex')
        plat_hash = hashes.get(platform)
        if isinstance(plat_hash, str) and plat_hash.lower() != installer_sha:
            errors.append(f'human-signoff.json installer_sha256.{platform} is {plat_hash!r}, not this installer\'s {installer_sha}')
    reviewer = signoff.get('reviewer')
    if not isinstance(reviewer, str) or not reviewer.strip():
        errors.append('human-signoff.json reviewer is missing')
    else:
        if has_hosted_marker(reviewer):
            errors.append(f'human-signoff.json reviewer cannot be a CI runner ({reviewer!r})')
        rlow = reviewer.strip().lower()
        if builder and rlow == builder.strip().lower():
            errors.append('airgap violation: human-signoff.json reviewer must be distinct from builder')
        if tester and rlow == tester.strip().lower():
            errors.append('airgap violation: human-signoff.json reviewer must be distinct from automated VM tester')
    if signoff.get('result') != 'pass':
        errors.append(f'human-signoff.json result is {signoff.get("result")!r}, not "pass"')
    sdate = signoff.get('date')
    if not isinstance(sdate, str) or not ISO_DATE.fullmatch(sdate.strip()):
        errors.append(f'human-signoff.json date must be YYYY-MM-DD, not {sdate!r}')
    notes = signoff.get('notes')
    if not isinstance(notes, str) or not notes.strip():
        errors.append('human-signoff.json notes must summarize what the human reviewer verified')
    return errors, signoff


def problems(
    tag: str,
    platform: str,
    installer: str,
    records: Path,
    *,
    expected_commit: str | None = None,
    previous_tag: str | None = None,
    require_previous_tag: bool = False,
    require_human_signoff: bool = False,
    rc_tag: str = '',
) -> tuple[list[str], dict | None, dict | None]:
    record_path = records / tag / f'{platform}.json'
    if record_path.parent.is_symlink() or record_path.is_symlink():
        return [f'{record_path} is a symlink, not this release\'s own record'], None, None
    try:
        record = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return [
            f'no readable E2E record {record_path} ({exc.__class__.__name__}): '
            f'an independent test agent must test this {platform} build and record it (e2e/README.md)'
        ], None, None
    if not isinstance(record, dict):
        return [f'{record_path} is not a JSON object'], None, None

    out: list[str] = []
    target_ver: tuple[int, int, int] | None = None
    installer_sha = ''
    if platform == 'web':
        if not str(record.get('preview_url', '')).startswith('https://'):
            out.append('preview_url is missing (the deployed Vercel preview of this PR)')
    else:
        target_str = tag.removeprefix('v') if tag.startswith('v') else ''
        target_ver = parse_semver(target_str)
        if target_ver is None:
            out.append(f'target tag {tag!r} must be a semantic release tag vX.Y.Z')
        installer_sha = hashlib.sha256(Path(installer).read_bytes()).hexdigest()
        if str(record.get('installer_sha256', '')).lower() != installer_sha:
            out.append(f'installer_sha256 is {record.get("installer_sha256")!r}, not this installer\'s {installer_sha}')
        commit = record.get('estimator_commit')
        if not isinstance(commit, str) or not HEX40.fullmatch(commit):
            out.append('estimator_commit must be the 40-character lowercase Estimator commit SHA')
        elif expected_commit and commit != expected_commit:
            out.append(f'estimator_commit is {commit!r}, not this build\'s {expected_commit}')

        prev_tag_ver: tuple[int, int, int] | None = None
        if previous_tag:
            prev_tag_str = previous_tag.removeprefix('v') if previous_tag.startswith('v') else ''
            prev_tag_ver = parse_semver(prev_tag_str)
            if prev_tag_ver is None:
                out.append(f'current Latest tag {previous_tag!r} is not a valid vX.Y.Z release')
            elif target_ver is not None and not (prev_tag_ver < target_ver):
                out.append(f'current Latest {previous_tag!r} is not older than target {tag!r}')
        elif require_previous_tag:
            out.append('actual older public Latest tag is required (--previous-tag missing)')

        previous = record.get('previous_version')
        prev_ver = parse_semver(previous) if isinstance(previous, str) else None
        if prev_ver is None:
            out.append('previous_version must name an older public version (X.Y.Z)')
        elif target_ver is not None and not (prev_ver < target_ver):
            out.append(f'previous_version {previous!r} is not older than target {target_str!r} (downgrade or same-version is not an upgrade)')
        elif prev_tag_ver is not None and previous != previous_tag.removeprefix('v'):
            out.append(f'previous_version is {previous!r}, not the actual current Latest {previous_tag.removeprefix("v")!r}')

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

    rec_date: date | None = None
    builder_val = str(record.get('builder', '') or '')
    tester_val = str(record.get('tester', '') or '')
    if platform != 'web':
        date_val = record.get('date')
        if isinstance(date_val, str) and date_val.strip():
            if not ISO_DATE.fullmatch(date_val.strip()):
                out.append(f'date must be YYYY-MM-DD, not {date_val!r}')
            else:
                try:
                    rec_date = date.fromisoformat(date_val.strip())
                except ValueError:
                    out.append(f'date is not a valid calendar date: {date_val!r}')
        machine = record.get('machine')
        if builder_val.strip() and tester_val.strip():
            if builder_val.strip().lower() == tester_val.strip().lower():
                out.append('airgap violation: builder and tester must be separate agents/identities')
        for field_name, val in (('tester', record.get('tester')), ('machine', machine)):
            if isinstance(val, str) and has_hosted_marker(val):
                out.append(f'airgap violation: {field_name} cannot be a hosted CI or build runner ({val!r})')

    steps = record.get('steps') if isinstance(record.get('steps'), dict) else {}
    required_steps = WEB_STEPS if platform == 'web' else DESKTOP_STEPS + (MAC_EXTRA_STEPS if platform == 'macos' else [])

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
            else:
                if not is_valid_image(raw):
                    out.append(f'step {name} screenshot {file_val!r} is not a valid readable PNG, JPEG, or WebP image (>= {MIN_IMAGE_DIM}x{MIN_IMAGE_DIM})')
                if platform != 'web':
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
            if not isinstance(receipt, str) or not HEX32.fullmatch(receipt) or len(set(receipt)) < 6:
                out.append(f'step {name} must record a genuine 32-hex server report_id')
            elif receipt in receipts:
                out.append(f'step {name} reused server report_id {receipt!r}; fresh and upgrade need distinct receipts')
            else:
                receipts.add(receipt)
            status = step.get('report_http_status')
            if type(status) is not int or status not in (200, 201):
                out.append(f'step {name} must record confirmed report_http_status 200 or 201, got {status!r}')
            received_at = parse_utc_timestamp(step.get('report_received_at'))
            if received_at is None:
                out.append(f'step {name} must record UTC ISO-8601 report_received_at ending in Z')
            elif rec_date is not None and abs((received_at.date() - rec_date).days) > 1:
                out.append(f'step {name} report_received_at {step.get("report_received_at")!r} does not match record date {rec_date.isoformat()}')
            if step.get('server_receipt_confirmed') is not True:
                out.append(f'step {name} must set server_receipt_confirmed: true after verifying intake arrival')
            if name == 'upgrade_from_previous':
                if step.get('upgraded_from') != record.get('previous_version'):
                    out.append(f'step upgrade_from_previous upgraded_from must equal previous_version {record.get("previous_version")!r}')
                if step.get('upgraded_to') != tag.removeprefix('v'):
                    out.append(f'step upgrade_from_previous upgraded_to must equal target {tag.removeprefix("v")!r}')

    signoff: dict | None = None
    if platform != 'web' and require_human_signoff:
        signoff_errors, signoff = check_human_signoff(
            record_path.parent,
            tag,
            platform,
            installer_sha,
            expected_commit,
            rc_tag,
            builder_val,
            tester_val,
        )
        out.extend(signoff_errors)

    return out, record, signoff


def write_public_summary(path: Path, tag: str, platform: str, record: dict, signoff: dict | None) -> None:
    """Public-safe summary for public GitHub Actions logs: omits tester/machine/reviewer names and receipt IDs."""
    steps = record.get('steps') or {}
    takeoff = steps.get('mixed_takeoff') or {}
    step_count = len(DESKTOP_STEPS) + (len(MAC_EXTRA_STEPS) if platform == 'macos' else 0)
    lines = [
        f'- **{platform} ({tag}) — PASS** ({step_count}/{step_count} independent VM steps, readable screenshots, confirmed server receipts)',
        f"  - Installer SHA-256: `{record.get('installer_sha256', '')}`",
        f"  - Estimator commit: `{record.get('estimator_commit', '')}`",
        f"  - Upgrade & rollback verified: `{record.get('previous_version')}` -> `{tag.removeprefix('v')}` -> `{record.get('previous_version')}`",
        f"  - Mixed-trade AI takeoff: {takeoff.get('sheets_total')} sheets (non-E included), {takeoff.get('ai_marks_placed')} AI marks placed",
    ]
    if signoff is not None:
        lines.append(f"  - Human RC sign-off (`{signoff.get('rc_tag')}`): PASS (bound to all 3 final installer hashes, {signoff.get('date')})")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def write_private_summary(path: Path, tag: str, platform: str, record: dict, signoff: dict | None) -> None:
    """Full private summary (for local/private review only; never upload to public repos)."""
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
        f"- **Confirmed server receipts:** fresh `{steps.get('bug_report', {}).get('report_id')}` (HTTP {steps.get('bug_report', {}).get('report_http_status')}) · "
        f"upgrade `{steps.get('upgrade_from_previous', {}).get('report_id')}` (HTTP {steps.get('upgrade_from_previous', {}).get('report_http_status')})",
    ]
    if signoff is not None:
        lines.append(f"- **Human sign-off:** `{signoff.get('reviewer')}` approved `{signoff.get('rc_tag')}` ({signoff.get('date')})")
    lines.extend(['', '| Step | Result | Screenshot |', '|---|---|---|'])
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
    parser.add_argument('--previous-tag', default='', help='Actual current public Latest tag (vX.Y.Z)')
    parser.add_argument('--require-previous-tag', action='store_true', help='Fail closed if --previous-tag is missing or invalid')
    parser.add_argument('--require-human-signoff', action='store_true', help='Require human-signoff.json bound to --rc-tag and all 3 installer hashes')
    parser.add_argument('--rc-tag', default='', help='Private human-tester RC draft tag (rc-vX.Y.Z-N)')
    parser.add_argument('--public-summary', default='', help='Write a public-safe Markdown summary (omits tester details and receipt IDs)')
    parser.add_argument('--summary', default='', help='Write a full private Markdown summary (local/private use only)')
    args = parser.parse_args(argv)

    if args.platform == 'web':
        changed = Path(args.changed_file).read_text(encoding='utf-8').splitlines()
        if changed != ['ALL'] and not any(web_touched(p) for p in changed):
            print('no front-end change for web, record not required')
            return 0

    found, record, signoff = problems(
        args.tag,
        args.platform,
        args.installer,
        Path(args.records),
        expected_commit=args.commit or None,
        previous_tag=args.previous_tag or None,
        require_previous_tag=args.require_previous_tag,
        require_human_signoff=args.require_human_signoff,
        rc_tag=args.rc_tag,
    )
    for line in found:
        print(f'::error::E2E record ({args.platform}): {line}')
    if not found:
        if args.public_summary and args.platform != 'web' and record is not None:
            write_public_summary(Path(args.public_summary), args.tag, args.platform, record, signoff)
        if args.summary and args.platform != 'web' and record is not None:
            write_private_summary(Path(args.summary), args.tag, args.platform, record, signoff)
        print(f'E2E record for {args.platform} {args.tag}: passed every required check')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
