"""Cryptographic validator for signed Takeoff Pal update notes (latest.json + latest.json.sig).

Verifies before approval and again before publish:
- Ed25519 signature over the exact raw latest.json bytes using signing-policy.json's update_public_key.
- Positive integer sequence (> prior Latest sequence when provided).
- Per-platform stamped app/update-feed.json REQUIRED for every platform named in latest.json (prevents
  publishing an update that orphans installed users from future updates), matching url, public_key, and sequence.
- Platform entries (windows required; mac/mac-x64 only when signing-policy.json mac == "required"; linux optional):
  exact Estimator commit, exact file byte count, exact SHA-256, and exact release download URL.
- Optional rollout schedule (UTC ISO-8601 start_utc ending in Z, strictly increasing hours, non-decreasing 0..100%).

  uv run --no-project --with cryptography==50.0.1 python -I .github/check-update-note.py \
    --note latest.json --sig latest.json.sig --policy .github/signing-policy.json \
    --repo Timothy-design77/takeoffpal-releases --tag v5.3.0 --commit <40-hex> \
    (--assets-dir <dir> | --assets-meta <json>) [--min-sequence N] \
    --stamped-feed windows=<path> [--stamped-feed mac=<path>] [--stamped-feed linux=<path>] [--summary <md>]
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HEX40 = re.compile(r'^[0-9a-f]{40}$')
HEX64 = re.compile(r'^[0-9a-f]{64}$')
ALLOWED_TOP = {'sequence', 'rollout', 'windows', 'mac', 'mac-x64', 'linux'}
PLATFORM_FILES = {
    'windows': 'TakeoffPal-Setup.exe',
    'mac': 'TakeoffPal-Mac-arm64.dmg',
    'mac-x64': 'TakeoffPal-Mac-x64.dmg',
    'linux': 'TakeoffPal-Linux-x86_64.AppImage',
}


def load_assets(assets_dir: Path | None, assets_meta: Path | None) -> dict[str, dict]:
    if assets_meta is not None:
        raw = json.loads(assets_meta.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            raise ValueError('assets-meta must be a JSON object')
        return raw
    assert assets_dir is not None
    out: dict[str, dict] = {}
    for p in assets_dir.iterdir():
        if p.is_file():
            data = p.read_bytes()
            out[p.name] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    return out


def parse_stamped_feeds(specs: list[str]) -> tuple[dict[str, dict], list[str]]:
    feeds: dict[str, dict] = {}
    errors: list[str] = []
    for spec in specs:
        if '=' not in spec:
            errors.append(f'stamped-feed must be PLATFORM=PATH, got {spec!r}')
            continue
        plat, raw_path = spec.split('=', 1)
        if plat not in PLATFORM_FILES:
            errors.append(f'stamped-feed platform {plat!r} is unknown')
            continue
        p = Path(raw_path)
        if not p.is_file():
            errors.append(f'stamped feed for {plat} is missing at {p}')
            continue
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
        except Exception as exc:
            errors.append(f'stamped feed for {plat} is unreadable JSON: {exc}')
            continue
        if not isinstance(data, dict):
            errors.append(f'stamped feed for {plat} is not a JSON object')
            continue
        feeds[plat] = data
    return feeds, errors


def validate_note(
    note_bytes: bytes,
    sig_text: str,
    policy: dict,
    repo: str,
    tag: str,
    expected_commit: str,
    assets: dict[str, dict],
    *,
    min_sequence: int | None = None,
    stamped_feeds: dict[str, dict] | None = None,
) -> tuple[list[str], dict | None]:
    errors: list[str] = []
    if not HEX40.fullmatch(expected_commit):
        errors.append(f'expected commit is not a 40-char lowercase hex SHA: {expected_commit!r}')

    pub_b64 = policy.get('update_public_key')
    if not isinstance(pub_b64, str) or not pub_b64.strip():
        return ['signing-policy.json is missing update_public_key'], None
    try:
        pub_raw = base64.b64decode(pub_b64.strip(), validate=True)
        pub_key = Ed25519PublicKey.from_public_bytes(pub_raw)
    except Exception as exc:
        return [f'signing-policy.json update_public_key is invalid: {exc}'], None

    try:
        sig_raw = base64.b64decode(sig_text.strip(), validate=True)
        if len(sig_raw) != 64:
            errors.append(f'latest.json.sig must decode to 64 bytes, got {len(sig_raw)}')
        else:
            pub_key.verify(sig_raw, note_bytes)
    except InvalidSignature:
        errors.append('latest.json.sig failed Ed25519 signature verification against signing-policy.json update_public_key')
    except Exception as exc:
        errors.append(f'latest.json.sig is unreadable ({exc})')

    try:
        note = json.loads(note_bytes.decode('utf-8'))
    except Exception as exc:
        errors.append(f'latest.json is not valid UTF-8 JSON: {exc}')
        return errors, None
    if not isinstance(note, dict):
        errors.append('latest.json must be a JSON object')
        return errors, None

    extra_keys = sorted(set(note.keys()) - ALLOWED_TOP)
    if extra_keys:
        errors.append(f'latest.json has unexpected top-level keys: {extra_keys}')

    seq = note.get('sequence')
    if type(seq) is not int or seq < 1:
        errors.append(f'latest.json sequence must be a positive integer, got {seq!r}')
    elif min_sequence is not None and seq <= min_sequence:
        errors.append(f'latest.json sequence {seq} must be greater than prior Latest sequence {min_sequence}')

    expected_feed_url = f'https://github.com/{repo}/releases/latest/download/latest.json'
    feeds = stamped_feeds or {}
    if 'windows' not in note:
        errors.append('latest.json must include a windows entry')

    mac_policy = policy.get('mac')
    for platform, filename in PLATFORM_FILES.items():
        if platform not in note:
            continue
        if platform in ('mac', 'mac-x64') and mac_policy != 'required':
            errors.append(f'latest.json names {platform}, but signing-policy.json mac is {mac_policy!r} (must be "required")')
        entry = note[platform]
        if not isinstance(entry, dict):
            errors.append(f'latest.json {platform} entry must be an object')
            continue
        if filename not in assets:
            errors.append(f'latest.json names {platform} ({filename}), which is not in the tested draft assets')
            continue
        actual = assets[filename]
        commit = entry.get('commit')
        if not isinstance(commit, str) or commit != expected_commit:
            errors.append(f'latest.json {platform}.commit is {commit!r}, not verified commit {expected_commit!r}')
        size = entry.get('bytes')
        if type(size) is not int or size != actual['bytes']:
            errors.append(f'latest.json {platform}.bytes is {size!r}, not actual {actual["bytes"]}')
        sha = entry.get('sha256')
        if not isinstance(sha, str) or not HEX64.fullmatch(sha) or sha != actual['sha256'].lower():
            errors.append(f'latest.json {platform}.sha256 is {sha!r}, not actual {actual["sha256"].lower()!r}')
        expected_url = f'https://github.com/{repo}/releases/download/{tag}/{filename}'
        url = entry.get('url')
        if not isinstance(url, str) or url != expected_url:
            errors.append(f'latest.json {platform}.url is {url!r}, not {expected_url!r}')

        # Every platform published in latest.json MUST ship a matching stamped app/update-feed.json,
        # otherwise users who auto-update onto it lose their feed and never receive the next update.
        feed = feeds.get(platform)
        if not isinstance(feed, dict):
            errors.append(
                f'latest.json names {platform}, but the tested {platform} build has no stamped app/update-feed.json '
                '(publishing an unstamped build would orphan updated users from future updates)'
            )
        else:
            if feed.get('public_key') != pub_b64.strip():
                errors.append(f'stamped {platform} app/update-feed.json public_key differs from signing-policy.json update_public_key')
            if feed.get('url') != expected_feed_url:
                errors.append(f'stamped {platform} app/update-feed.json url {feed.get("url")!r} is not {expected_feed_url!r}')
            if type(seq) is int and feed.get('sequence') != seq:
                errors.append(f'stamped {platform} app/update-feed.json sequence {feed.get("sequence")!r} differs from latest.json sequence {seq}')

    if 'rollout' in note:
        r = note['rollout']
        if not isinstance(r, dict):
            errors.append('latest.json rollout must be an object')
        else:
            start = r.get('start_utc')
            if not isinstance(start, str) or not start.endswith('Z'):
                errors.append(f'rollout.start_utc must be UTC ISO-8601 ending in Z: {start!r}')
            else:
                try:
                    datetime.fromisoformat(start.replace('Z', '+00:00'))
                except ValueError as exc:
                    errors.append(f'rollout.start_utc is not a valid timestamp: {exc}')
            stages = r.get('stages')
            if not isinstance(stages, list) or not stages:
                errors.append('rollout.stages must be a non-empty list')
            else:
                prev_h, prev_p = -1, -1
                for stage in stages:
                    if not isinstance(stage, dict):
                        errors.append(f'rollout stage must be an object: {stage!r}')
                        continue
                    h, p = stage.get('hours'), stage.get('percent')
                    if type(h) is not int or h < 0 or h <= prev_h:
                        errors.append(f'rollout hours must be strictly increasing non-negative integers: {stage!r}')
                    if type(p) is not int or not 0 <= p <= 100 or p < prev_p:
                        errors.append(f'rollout percent must be non-decreasing 0..100 integers: {stage!r}')
                    if type(h) is int:
                        prev_h = h
                    if type(p) is int:
                        prev_p = p

    return errors, note


def write_summary(path: Path, note: dict, note_sha: str, sig_sha: str) -> None:
    platforms = [k for k in PLATFORM_FILES if k in note]
    rollout = note.get('rollout')
    lines = [
        f'- **Update note (`latest.json`):** Ed25519 signature VERIFIED · sequence `{note["sequence"]}` · platforms: `{", ".join(platforms)}` (matching per-platform feed stamps verified)',
        f'  - `latest.json` SHA-256: `{note_sha}`',
        f'  - `latest.json.sig` SHA-256: `{sig_sha}`',
    ]
    if isinstance(rollout, dict):
        stages = ', '.join(f'{s["percent"]}% @ +{s["hours"]}h' for s in rollout.get('stages', []))
        lines.append(f'- **Passive rollout schedule (stamped compatible clients only):** starts `{rollout["start_utc"]}` -> {stages}')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Cryptographically verify latest.json + latest.json.sig against tested files.')
    parser.add_argument('--note', type=Path, required=True)
    parser.add_argument('--sig', type=Path, required=True)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--repo', required=True)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--commit', required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--assets-dir', type=Path)
    source.add_argument('--assets-meta', type=Path)
    parser.add_argument('--min-sequence', type=int, default=None)
    parser.add_argument('--stamped-feed', action='append', default=[], help='PLATFORM=PATH to unpacked app/update-feed.json')
    parser.add_argument('--summary', type=Path, default=None)
    args = parser.parse_args(argv)

    note_bytes = args.note.read_bytes()
    sig_bytes = args.sig.read_bytes()
    sig_text = sig_bytes.decode('utf-8')
    policy = json.loads(args.policy.read_text(encoding='utf-8'))
    assets = load_assets(args.assets_dir, args.assets_meta)
    stamped, stamp_errors = parse_stamped_feeds(args.stamped_feed)

    errors, note = validate_note(
        note_bytes,
        sig_text,
        policy,
        args.repo,
        args.tag,
        args.commit,
        assets,
        min_sequence=args.min_sequence,
        stamped_feeds=stamped,
    )
    errors = stamp_errors + errors
    for err in errors:
        print(f'::error::Update note: {err}')
    if errors:
        return 1
    assert note is not None
    if args.summary is not None:
        write_summary(
            args.summary,
            note,
            hashlib.sha256(note_bytes).hexdigest(),
            hashlib.sha256(sig_bytes).hexdigest(),
        )
    print(f'Update note for {args.tag} (sequence {note["sequence"]}): Ed25519 signature, matching feed stamps, and all tested file hashes/sizes verified')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
