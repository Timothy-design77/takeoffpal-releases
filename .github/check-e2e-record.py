"""Ship and Pre-release E2E gate: every desktop build requires cryptographically authenticated,
git-tracked independent VM fresh-install & upgrade proof (from the actual older Latest),
full pixel-decoded screenshots bound by SHA-256, real AI takeoff (via OS file picker from
another folder), right-click paste, private Vercel Blob intake confirmation (HTTP 201),
packaged version match, and rollback proof. Ship additionally requires an Ed25519-signed
human-signoff.json bound to the private RC draft and all three final installer hashes.

  uv run --no-project --with pillow==13.0.0 --with cryptography==50.0.1 \
    python -I .github/check-e2e-record.py <tag> <windows|macos|linux> <installer> <changed-paths file> <records dir> \
      --policy .github/signing-policy.json --git-repo <estimator dir> --packaged-version X.Y.Z \
      --commit SHA --previous-tag TAG --require-previous-tag \
      [--require-human-signoff --rc-tag rc-vX.Y.Z-N] [--public-summary MD] [--summary MD]
  python -I .github/check-e2e-record.py <tree hash of site/> web - <changed-paths file> e2e

All error output redacts private fields (tester, machine, reviewer, intake blob paths, timestamps, notes).
Exit 0 on pass; exit 1 with one line per problem."""
from __future__ import annotations

import argparse
import base64
from datetime import date, datetime, timezone
import fnmatch
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import zlib

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:
    InvalidSignature = Exception
    Ed25519PublicKey = None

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

HEX40 = re.compile(r'^[0-9a-f]{40}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
SEMVER = re.compile(r'^(\d+)\.(\d+)\.(\d+)$')
RC_TAG_RE = re.compile(r'^rc-v(\d+\.\d+\.\d+)-(\d+)$')
ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
# Exact path format written by Estimator site/api/report.py:store()
INTAKE_BLOB_RE = re.compile(r'^reports/(\d{8}-\d{6})-([0-9a-f]{16})\.zip$')
MIN_IMAGE_DIM = 64
HOSTED_CI_MARKERS = (
    'github-actions', 'github actions', 'ubuntu-latest', 'windows-latest',
    'macos-15', 'macos-latest', 'hosted runner', 'build.yml', 'install-test.yml', 'dependabot',
)
PNG_COLOR_CHANNELS = {0: (1, (1, 2, 4, 8, 16)), 2: (3, (8, 16)), 3: (1, (1, 2, 4, 8)), 4: (2, (8, 16)), 6: (4, (8, 16))}


def web_touched(path: str) -> bool:
    return any(path.startswith(p) if p.endswith('/') else fnmatch.fnmatchcase(path, p) for p in WEB_FRONTEND)


def parse_semver(text: str) -> tuple[int, int, int] | None:
    m = SEMVER.fullmatch(text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _stdlib_valid_png(data: bytes) -> bool:
    """Fallback full scanline PNG decoder for bare-stdlib web runs when Pillow is absent."""
    if len(data) < 33 or data[:8] != b'\x89PNG\r\n\x1a\n':
        return False
    pos, ihdr, idats, saw_iend = 8, None, [], False
    while pos + 12 <= len(data):
        length = struct.unpack('>I', data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        start, end = pos + 8, pos + 8 + length
        if end + 4 > len(data):
            return False
        cdata = data[start:end]
        if (zlib.crc32(ctype + cdata) & 0xffffffff) != struct.unpack('>I', data[end:end + 4])[0]:
            return False
        pos = end + 4
        if ihdr is None:
            if ctype != b'IHDR' or length != 13:
                return False
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack('>IIBBBBB', cdata)
            spec = PNG_COLOR_CHANNELS.get(color_type)
            if width < MIN_IMAGE_DIM or height < MIN_IMAGE_DIM or comp != 0 or flt != 0 or interlace not in (0, 1):
                return False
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
        return len(raw) == height * (1 + (width * channels * bit_depth + 7) // 8)
    return len(raw) >= height


def is_valid_image(data: bytes, *, require_pillow: bool = True) -> bool:
    """Full pixel decode of PNG, JPEG, or WebP (>= 64x64). Rejects stripped-DQT JPEGs and corrupt streams."""
    if Image is None:
        if require_pillow:
            return False
        return _stdlib_valid_png(data)
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ('PNG', 'JPEG', 'WEBP'):
                return False
            if img.width < MIN_IMAGE_DIM or img.height < MIN_IMAGE_DIM:
                return False
            img.load()
            pixels = img.tobytes()
            return len(pixels) > 0
    except Exception:
        return False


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


def _decode_key_map(policy: dict, field: str) -> tuple[dict[str, tuple[bytes, object]], list[str]]:
    errors: list[str] = []
    raw_map = policy.get(field)
    if not isinstance(raw_map, dict) or not raw_map:
        return {}, [f'signing-policy.json {field} must configure at least one authorized Ed25519 public key']
    parsed: dict[str, tuple[bytes, object]] = {}
    for ident, b64 in raw_map.items():
        if not isinstance(ident, str) or not ident.strip() or not isinstance(b64, str) or not b64.strip():
            errors.append(f'signing-policy.json {field} has an empty identity or public key')
            continue
        try:
            raw = base64.b64decode(b64.strip(), validate=True)
            key = Ed25519PublicKey.from_public_bytes(raw)
        except Exception:
            errors.append(f'signing-policy.json {field} contains an invalid Ed25519 public key')
            continue
        parsed[ident.strip()] = (raw, key)
    return parsed, errors


def _verify_sig_file(path: Path, key_obj, label: str) -> list[str]:
    sig_path = path.with_suffix(path.suffix + '.sig')
    if sig_path.is_symlink() or not sig_path.is_file():
        return [f'{label} signature file ({sig_path.name}) is missing or a symlink']
    try:
        sig_raw = base64.b64decode(sig_path.read_text(encoding='utf-8').strip(), validate=True)
        if len(sig_raw) != 64:
            return [f'{label} signature ({sig_path.name}) must decode to 64 bytes']
        key_obj.verify(sig_raw, path.read_bytes())
    except InvalidSignature:
        return [f'{label} signature ({sig_path.name}) failed Ed25519 verification for the claimed identity']
    except Exception:
        return [f'{label} signature ({sig_path.name}) is unreadable']
    return []


def _git_run(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)


def _git_tracked_clean(repo: Path, path: Path) -> str | None:
    try:
        rel = path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return None
    if _git_run(repo, 'ls-files', '--error-unmatch', '--', rel).returncode != 0:
        return None
    if _git_run(repo, 'diff', '--quiet', 'HEAD', '--', rel).returncode != 0:
        return None
    return rel


def _git_last_commit(repo: Path, rel: str) -> tuple[str, str, str, str, str] | None:
    res = _git_run(repo, 'log', '-1', '--format=%H%n%an%n%ae%n%cn%n%ce', 'HEAD', '--', rel)
    lines = res.stdout.splitlines()
    if res.returncode != 0 or len(lines) != 5 or not HEX40.fullmatch(lines[0]):
        return None
    return lines[0], lines[1], lines[2], lines[3], lines[4]


def _git_is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return _git_run(repo, 'merge-base', '--is-ancestor', older, newer).returncode == 0


def check_human_signoff(
    folder: Path,
    tag: str,
    platform: str,
    installer_sha: str,
    expected_commit: str | None,
    rc_tag: str,
    builder: str,
    tester: str,
    reviewer_keys: dict[str, tuple[bytes, object]],
    git_repo: Path | None,
    e2e_commit: str | None,
) -> tuple[list[str], dict | None]:
    errors: list[str] = []
    m = RC_TAG_RE.fullmatch(rc_tag or '')
    if not m or f'v{m.group(1)}' != tag:
        return [f'human sign-off requires a valid rc_tag matching rc-{tag}-<N>'], None
    path = folder / 'human-signoff.json'
    if path.is_symlink():
        return [f'e2e/{tag}/human-signoff.json is a symlink, not this release\'s own human sign-off'], None
    try:
        signoff = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return [f'no readable e2e/{tag}/human-signoff.json: human testing of {rc_tag} is required before Ship'], None
    if not isinstance(signoff, dict):
        return [f'e2e/{tag}/human-signoff.json is not a JSON object'], None

    if signoff.get('rc_tag') != rc_tag:
        errors.append(f'human-signoff.json rc_tag does not match {rc_tag}')
    commit = signoff.get('estimator_commit')
    if not isinstance(commit, str) or not HEX40.fullmatch(commit):
        errors.append('human-signoff.json estimator_commit must be a 40-char lowercase hex SHA')
    elif expected_commit and commit != expected_commit:
        errors.append(f'human-signoff.json estimator_commit does not match this build\'s {expected_commit}')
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
            errors.append(f'human-signoff.json installer_sha256.{platform} does not match this installer\'s {installer_sha}')
    reviewer = signoff.get('reviewer')
    if not isinstance(reviewer, str) or not reviewer.strip():
        errors.append('human-signoff.json reviewer is missing')
    else:
        rclean = reviewer.strip()
        if has_hosted_marker(rclean):
            errors.append('human-signoff.json reviewer cannot be a CI runner')
        if builder and rclean.lower() == builder.strip().lower():
            errors.append('airgap violation: human-signoff.json reviewer must be distinct from builder')
        if tester and rclean.lower() == tester.strip().lower():
            errors.append('airgap violation: human-signoff.json reviewer must be distinct from automated VM tester')
        key_entry = reviewer_keys.get(rclean)
        if key_entry is None:
            errors.append('human-signoff.json reviewer is not an authorized key in signing-policy.json human_reviewer_keys')
        else:
            errors.extend(_verify_sig_file(path, key_entry[1], 'human-signoff.json'))
    if signoff.get('result') != 'pass':
        errors.append('human-signoff.json result is not "pass"')
    sdate = signoff.get('date')
    if not isinstance(sdate, str) or not ISO_DATE.fullmatch(sdate.strip()):
        errors.append('human-signoff.json date must be YYYY-MM-DD')
    notes = signoff.get('notes')
    if not isinstance(notes, str) or not notes.strip():
        errors.append('human-signoff.json notes must summarize what the human reviewer verified')

    if git_repo is not None:
        rel_json = _git_tracked_clean(git_repo, path)
        rel_sig = _git_tracked_clean(git_repo, path.with_suffix('.json.sig'))
        if rel_json is None or rel_sig is None:
            errors.append('human-signoff.json and human-signoff.json.sig must be git-tracked and clean at the pinned evidence revision')
        else:
            meta = _git_last_commit(git_repo, rel_json)
            if meta is None:
                errors.append('cannot resolve git commit provenance for human-signoff.json')
            else:
                signoff_commit, an, ae, cn, ce = meta
                if expected_commit and signoff_commit == expected_commit:
                    errors.append('airgap violation: human-signoff.json cannot be committed in the build commit itself')
                if e2e_commit and signoff_commit == e2e_commit:
                    errors.append('airgap violation: human-signoff.json must be committed separately from automated VM E2E records')
                if e2e_commit and not _git_is_ancestor(git_repo, e2e_commit, signoff_commit):
                    errors.append('airgap violation: human-signoff.json commit must come after the automated VM E2E commit')
                if any(has_hosted_marker(x) for x in (an, ae, cn, ce)):
                    errors.append('airgap violation: human-signoff.json commit author/committer cannot be a CI bot')

    return errors, signoff


def problems(
    tag: str,
    platform: str,
    installer: str,
    records: Path,
    *,
    expected_commit: str | None = None,
    packaged_version: str | None = None,
    previous_tag: str | None = None,
    require_previous_tag: bool = False,
    require_human_signoff: bool = False,
    rc_tag: str = '',
    policy_path: Path | None = None,
    git_repo: Path | None = None,
) -> tuple[list[str], dict | None, dict | None]:
    record_path = records / tag / f'{platform}.json'
    if record_path.parent.is_symlink() or record_path.is_symlink():
        return [f'e2e/{tag}/{platform}.json is a symlink, not this release\'s own record'], None, None
    try:
        record = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return [
            f'no readable E2E record e2e/{tag}/{platform}.json: '
            f'an independent test agent must test this {platform} build and record it (e2e/README.md)'
        ], None, None
    if not isinstance(record, dict):
        return [f'e2e/{tag}/{platform}.json is not a JSON object'], None, None

    out: list[str] = []
    target_ver: tuple[int, int, int] | None = None
    installer_sha = ''
    tester_keys: dict[str, tuple[bytes, object]] = {}
    reviewer_keys: dict[str, tuple[bytes, object]] = {}
    e2e_commit: str | None = None

    if platform == 'web':
        if not str(record.get('preview_url', '')).startswith('https://'):
            out.append('preview_url is missing (the deployed Vercel preview of this PR)')
    else:
        if Image is None:
            return ['Pillow is required to fully decode desktop E2E screenshots (run with --with pillow==13.0.0)'], None, None
        if Ed25519PublicKey is None:
            return ['cryptography is required to authenticate E2E and human-signoff signatures'], None, None
        if policy_path is None or not policy_path.is_file():
            out.append('signing-policy.json (--policy) is required to authenticate E2E tester and human reviewer keys')
        else:
            try:
                policy = json.loads(policy_path.read_text(encoding='utf-8'))
            except Exception:
                policy = {}
                out.append('signing-policy.json is unreadable JSON')
            tester_keys, t_errs = _decode_key_map(policy, 'e2e_tester_keys')
            out.extend(t_errs)
            if require_human_signoff or policy.get('human_reviewer_keys'):
                reviewer_keys, r_errs = _decode_key_map(policy, 'human_reviewer_keys')
                if require_human_signoff:
                    out.extend(r_errs)
            # Tester keys and human reviewer keys MUST be strictly disjoint (neither identity nor key material shared).
            if tester_keys and reviewer_keys:
                if {k.lower() for k in tester_keys} & {k.lower() for k in reviewer_keys}:
                    out.append('airgap violation: signing-policy.json e2e_tester_keys and human_reviewer_keys must have disjoint identities')
                if {v[0] for v in tester_keys.values()} & {v[0] for v in reviewer_keys.values()}:
                    out.append('airgap violation: signing-policy.json e2e_tester_keys and human_reviewer_keys must not share a public key')

        target_str = tag.removeprefix('v') if tag.startswith('v') else ''
        target_ver = parse_semver(target_str)
        if target_ver is None:
            out.append(f'target tag {tag!r} must be a semantic release tag vX.Y.Z')
        if packaged_version is not None:
            if not packaged_version or parse_semver(packaged_version) is None:
                out.append('packaged app version in build-manifest.json is missing or not X.Y.Z')
            elif target_str and packaged_version != target_str:
                out.append(f'packaged app version {packaged_version!r} does not match target tag {tag!r}')

        installer_sha = hashlib.sha256(Path(installer).read_bytes()).hexdigest()
        if str(record.get('installer_sha256', '')).lower() != installer_sha:
            out.append(f'installer_sha256 does not match this installer\'s {installer_sha}')
        commit = record.get('estimator_commit')
        if not isinstance(commit, str) or not HEX40.fullmatch(commit):
            out.append('estimator_commit must be the 40-character lowercase Estimator commit SHA')
        elif expected_commit and commit != expected_commit:
            out.append(f'estimator_commit does not match this build\'s {expected_commit}')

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
        out.append('result is not "pass"')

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
                out.append('date must be YYYY-MM-DD')
            else:
                try:
                    rec_date = date.fromisoformat(date_val.strip())
                except ValueError:
                    out.append('date is not a valid calendar date')
        machine = record.get('machine')
        if builder_val.strip() and tester_val.strip():
            if builder_val.strip().lower() == tester_val.strip().lower():
                out.append('airgap violation: builder and tester must be separate agents/identities')
        for field_name, val in (('tester', record.get('tester')), ('machine', machine)):
            if isinstance(val, str) and has_hosted_marker(val):
                out.append(f'airgap violation: {field_name} cannot be a hosted CI or build runner')

        # Authenticate the VM E2E record via its Ed25519 signature under signing-policy.json e2e_tester_keys
        if tester_val.strip() and tester_keys:
            key_entry = tester_keys.get(tester_val.strip())
            if key_entry is None:
                out.append('tester identity is not an authorized key in signing-policy.json e2e_tester_keys')
            else:
                out.extend(_verify_sig_file(record_path, key_entry[1], f'e2e/{tag}/{platform}.json'))

        # Verify git-tracked provenance of <platform>.json and its signature
        if git_repo is not None:
            rel_json = _git_tracked_clean(git_repo, record_path)
            rel_sig = _git_tracked_clean(git_repo, record_path.with_suffix('.json.sig'))
            if rel_json is None or rel_sig is None:
                out.append(f'e2e/{tag}/{platform}.json and its .sig must be git-tracked and clean at the pinned evidence revision')
            else:
                meta = _git_last_commit(git_repo, rel_json)
                if meta is None:
                    out.append(f'cannot resolve git commit provenance for e2e/{tag}/{platform}.json')
                else:
                    e2e_commit, an, ae, cn, ce = meta
                    if expected_commit and e2e_commit == expected_commit:
                        out.append(f'airgap violation: e2e/{tag}/{platform}.json cannot be committed in the build commit itself')
                    if expected_commit and not _git_is_ancestor(git_repo, expected_commit, e2e_commit):
                        out.append(f'airgap violation: e2e/{tag}/{platform}.json commit must come after the tested build commit')
                    if any(has_hosted_marker(x) for x in (an, ae, cn, ce)):
                        out.append(f'airgap violation: e2e/{tag}/{platform}.json commit author/committer cannot be a CI bot')

    steps = record.get('steps') if isinstance(record.get('steps'), dict) else {}
    required_steps = WEB_STEPS if platform == 'web' else DESKTOP_STEPS + (MAC_EXTRA_STEPS if platform == 'macos' else [])

    seen_paths: set[Path] = set()
    seen_hashes: set[str] = set()
    intake_paths: set[str] = set()

    def check_shot(step_name: str, step_dict: dict, file_key: str, sha_key: str | None) -> None:
        file_val = step_dict.get(file_key)
        shot = plain_screenshot(record_path.parent, file_val)
        if shot is None:
            out.append(f'step {step_name} {file_key} is missing, a symlink, or outside the release proof folder')
            return
        if platform != 'web' and git_repo is not None and _git_tracked_clean(git_repo, shot) is None:
            out.append(f'step {step_name} {file_key} must be git-tracked and clean at the pinned evidence revision')
        raw = shot.read_bytes()
        if len(raw) == 0:
            out.append(f'step {step_name} {file_key} is empty')
            return
        if not is_valid_image(raw, require_pillow=(platform != 'web')):
            out.append(f'step {step_name} {file_key} failed full PNG/JPEG/WebP pixel decode (>= {MIN_IMAGE_DIM}x{MIN_IMAGE_DIM})')
        digest = hashlib.sha256(raw).hexdigest()
        if platform != 'web':
            if sha_key is not None:
                claimed = step_dict.get(sha_key)
                if not isinstance(claimed, str) or not HEX64.fullmatch(claimed.lower()) or claimed.lower() != digest:
                    out.append(f'step {step_name} {sha_key} is missing or does not match the image file bytes')
            resolved = shot.resolve()
            if resolved in seen_paths:
                out.append(f'step {step_name} reused a screenshot file from another step')
            if digest in seen_hashes:
                out.append(f'step {step_name} reused identical screenshot image bytes from another step')
            seen_paths.add(resolved)
            seen_hashes.add(digest)

    for name in required_steps:
        step = steps.get(name)
        if not isinstance(step, dict):
            out.append(f'step {name} is missing')
            continue
        if step.get('result') != 'pass':
            out.append(f'step {name} result is not "pass"')

        check_shot(name, step, 'screenshot', 'screenshot_sha256' if platform != 'web' else None)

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
            if step.get('real_file_picker_other_folder') is not True:
                out.append('step mixed_takeoff must set real_file_picker_other_folder: true (choose plan via OS file picker from another folder)')
            sheets_total = step.get('sheets_total')
            if type(sheets_total) is not int or sheets_total < 2:
                out.append('step mixed_takeoff must record integer sheets_total >= 2')
            marks = step.get('ai_marks_placed')
            if type(marks) is not int or marks < 1:
                out.append('step mixed_takeoff must record integer ai_marks_placed >= 1 from a real AI takeoff')
        elif name == 'copy_paste':
            if step.get('right_click_paste') is not True:
                out.append('step copy_paste must set right_click_paste: true (copy and paste through the right-click menu)')
        elif name in ('bug_report', 'upgrade_from_previous'):
            # Real contract of Estimator feedback.py + site/api/report.py: HTTP 201 empty body,
            # private Vercel Blob object stored at reports/YYYYMMDD-HHMMSS-<16-hex>.zip, confirmed in private intake.
            blob_path = step.get('intake_blob_path')
            m_blob = INTAKE_BLOB_RE.fullmatch(blob_path) if isinstance(blob_path, str) else None
            blob_dt: datetime | None = None
            if m_blob is None or len(set(m_blob.group(2))) < 5:
                out.append(f'step {name} must record a genuine private intake_blob_path (reports/YYYYMMDD-HHMMSS-<16-hex>.zip)')
            else:
                try:
                    blob_dt = datetime.strptime(m_blob.group(1), '%Y%m%d-%H%M%S').replace(tzinfo=timezone.utc)
                except ValueError:
                    out.append(f'step {name} intake_blob_path timestamp is invalid')
                if blob_path in intake_paths:
                    out.append(f'step {name} reused an intake_blob_path from another step; fresh and upgrade need distinct arrivals')
                else:
                    intake_paths.add(blob_path)

            if step.get('report_http_status') is not True and step.get('report_http_status') != 201:
                out.append(f'step {name} must record confirmed report_http_status 201 (site/api/report.py contract)')
            elif type(step.get('report_http_status')) is not int or step.get('report_http_status') != 201:
                out.append(f'step {name} must record integer report_http_status 201 (site/api/report.py contract)')

            received_at = parse_utc_timestamp(step.get('report_received_at'))
            if received_at is None:
                out.append(f'step {name} must record UTC ISO-8601 report_received_at ending in Z')
            else:
                if rec_date is not None and abs((received_at.date() - rec_date).days) > 1:
                    out.append(f'step {name} report_received_at does not match the record date')
                if blob_dt is not None and abs((received_at - blob_dt).total_seconds()) > 60:
                    out.append(f'step {name} report_received_at disagrees with the timestamp in intake_blob_path')

            if step.get('server_receipt_confirmed') is not True:
                out.append(f'step {name} must set server_receipt_confirmed: true after verifying private Blob intake arrival')
            check_shot(name, step, 'intake_evidence_screenshot', 'intake_evidence_screenshot_sha256')

            if name == 'upgrade_from_previous':
                if step.get('upgraded_from') != record.get('previous_version'):
                    out.append('step upgrade_from_previous upgraded_from must equal previous_version')
                if step.get('upgraded_to') != tag.removeprefix('v'):
                    out.append('step upgrade_from_previous upgraded_to must equal target release version')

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
            reviewer_keys,
            git_repo,
            e2e_commit,
        )
        out.extend(signoff_errors)

    return out, record, signoff


def write_public_summary(path: Path, tag: str, platform: str, record: dict, signoff: dict | None) -> None:
    """Public-safe summary for public GitHub Actions logs: omits tester/machine/reviewer names and intake paths."""
    steps = record.get('steps') or {}
    takeoff = steps.get('mixed_takeoff') or {}
    step_count = len(DESKTOP_STEPS) + (len(MAC_EXTRA_STEPS) if platform == 'macos' else 0)
    lines = [
        f'- **{platform} ({tag}) — PASS** ({step_count}/{step_count} Ed25519-authenticated VM steps, Pillow-decoded screenshots, private HTTP 201 intake confirmed)',
        f"  - Installer SHA-256: `{record.get('installer_sha256', '')}`",
        f"  - Estimator commit: `{record.get('estimator_commit', '')}`",
        f"  - Upgrade & rollback verified: `{record.get('previous_version')}` -> `{tag.removeprefix('v')}` -> `{record.get('previous_version')}`",
        f"  - Mixed-trade AI takeoff (OS file picker from other folder) & right-click paste: {takeoff.get('sheets_total')} sheets (non-E included), {takeoff.get('ai_marks_placed')} AI marks placed",
    ]
    if signoff is not None:
        lines.append(f"  - Ed25519-authenticated human RC sign-off (`{signoff.get('rc_tag')}`): PASS (bound to all 3 final installer hashes, {signoff.get('date')})")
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
        f"- **Confirmed private intake blobs (HTTP 201):** fresh `{steps.get('bug_report', {}).get('intake_blob_path')}` · "
        f"upgrade `{steps.get('upgrade_from_previous', {}).get('intake_blob_path')}`",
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
    parser.add_argument('--policy', type=Path, default=None, help='Path to .github/signing-policy.json')
    parser.add_argument('--git-repo', type=Path, default=None, help='Private Estimator git clone at pinned evidence_commit')
    parser.add_argument('--packaged-version', default=None, help='Version recorded in build-manifest.json (must match tag)')
    parser.add_argument('--commit', default='', help='Expected 40-hex Estimator source_commit from build-manifest.json')
    parser.add_argument('--previous-tag', default='', help='Actual current public Latest tag (vX.Y.Z)')
    parser.add_argument('--require-previous-tag', action='store_true', help='Fail closed if --previous-tag is missing or invalid')
    parser.add_argument('--require-human-signoff', action='store_true', help='Require signed human-signoff.json bound to --rc-tag and all 3 installer hashes')
    parser.add_argument('--rc-tag', default='', help='Private human-tester RC draft tag (rc-vX.Y.Z-N)')
    parser.add_argument('--public-summary', default='', help='Write a public-safe Markdown summary (omits tester details and intake paths)')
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
        packaged_version=args.packaged_version,
        previous_tag=args.previous_tag or None,
        require_previous_tag=args.require_previous_tag,
        require_human_signoff=args.require_human_signoff,
        rc_tag=args.rc_tag,
        policy_path=args.policy,
        git_repo=args.git_repo,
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
