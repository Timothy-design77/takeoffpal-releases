#!/usr/bin/env python3
"""Ship's candidate and publish checks (contract: .github/RELEASE-CONTRACT.md). `check` needs cryptography
(ship.yml: uv run --with cryptography==46.0.3); the others use the standard library only.

  release-check.py freeze <release.json> <candidate.json>
      release.json: `gh release view --json isDraft,assets` of the draft. Writes {asset: sha256} for exactly the eight
      assets from GitHub's own digests. Everything later is compared with this one frozen candidate.
  release-check.py preflight <run.json> <preflight-result.json> <candidate.json> <tag> <releases-sha>
      run.json: `gh api .../actions/runs/<id>` of the L14 release preflight. It must be that workflow file, dispatched
      on main from this same releases commit, completed with success; its result must be a pass for this tag, name a
      full Estimator commit matching the tag, and list the candidate's installer and .sha256 digests exactly.
  release-check.py check <draft-dir> <verified-dir> <candidate-dir> <repo> <tag> <public-key-file> <previous-latest.json>
      draft-dir: every asset downloaded again; verified-dir: <installer>.sha256 and <installer>.signed from each check
      leg; candidate-dir: candidate.json and preflight-result.json. The previous note is required (no fallback).
  release-check.py digests <candidate.json> <assets.json> draft|published
      GitHub's digests right before (or after) publishing must still be the frozen candidate.

The note is checked as updates.py RemoteFeed takes it, and stricter: Ed25519 over the exact note bytes with the key every
build trusts; an integer sequence above the current Latest's; per system exactly commit/url/bytes/sha256, the exact tag
url, bytes an integer in the client's range and equal to the size, the verified digest, and one full commit shared by
all entries and equal to the preflight's; a mac entry only for a DMG the macOS leg verified as signed and notarized.
Exit 0 = pass; any failure prints one line and exits 1.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
from pathlib import Path

INSTALLERS = {
    "windows": "TakeoffPal-Setup.exe",
    "mac": "TakeoffPal-Mac-arm64.dmg",
    "linux": "TakeoffPal-Linux-x86_64.AppImage",
}
NOTE, SIG = "latest.json", "latest.json.sig"
SIDECARS = [f"{n}.sha256" for n in INSTALLERS.values()]
EXPECTED = sorted([*INSTALLERS.values(), *SIDECARS, NOTE, SIG])
HEX64 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
SETUP_BYTES = 2 << 30  # updates.py _SETUP_BYTES
PREFLIGHT_WORKFLOW = ".github/workflows/release-preflight.yml"


def fail(message: str) -> None:
    print(f"release-check: {message}", file=sys.stderr)
    raise SystemExit(1)


def load(path: Path):
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        fail(f"{Path(path).name} is missing or not JSON")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def first_word(path: Path) -> str:
    try:
        word = path.read_text(encoding="utf-8").split()[0].lower()
    except (OSError, IndexError, UnicodeDecodeError):
        fail(f"{path.name} is missing or empty")
    if not HEX64.fullmatch(word):
        fail(f"{path.name} does not start with a SHA-256")
    return word


def commit8_of(tag: str) -> str:
    commit8 = tag.rsplit("-", 1)[-1]
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        fail("the tag must end in -<commit8>")
    return commit8


def asset_digests(release: dict) -> dict:
    have = {}
    for asset in release.get("assets", []):
        digest = str(asset.get("digest") or "")
        if not digest.startswith("sha256:") or not HEX64.fullmatch(digest[7:]):
            fail(f"GitHub reports no sha256 digest for {asset.get('name')}")
        have[asset["name"]] = digest[7:]
    return have


def freeze(release_json: Path, out: Path) -> None:
    release = load(release_json)
    if release.get("isDraft") is not True:
        fail("the release is not a draft")
    have = asset_digests(release)
    if sorted(have) != EXPECTED:
        fail(f"the draft must hold exactly {' '.join(EXPECTED)}, not {' '.join(sorted(have))}")
    out.write_text(json.dumps(have, indent=2, sort_keys=True) + "\n")
    print(f"release-check: candidate frozen ({len(have)} assets)")


def preflight(run_json: Path, result_json: Path, candidate_json: Path, tag: str, releases_sha: str) -> None:
    run, result, candidate = load(run_json), load(result_json), load(candidate_json)
    checks = {
        "workflow file": run.get("path") == PREFLIGHT_WORKFLOW,
        "dispatched by hand": run.get("event") == "workflow_dispatch",
        "on main": run.get("head_branch") == "main",
        "same releases commit as this Ship run": run.get("head_sha") == releases_sha,
        "completed with success": run.get("status") == "completed" and run.get("conclusion") == "success",
    }
    bad = [name for name, ok in checks.items() if not ok]
    if bad:
        fail("the preflight run is not usable: " + ", ".join(bad))
    if result.get("result") != "pass" or result.get("tag") != tag or result.get("releases_sha") != releases_sha:
        fail("the preflight result is not a pass for this tag from this releases commit")
    estimator = result.get("estimator_commit")
    if not (isinstance(estimator, str) and COMMIT.fullmatch(estimator) and estimator.startswith(commit8_of(tag))):
        fail("the preflight result does not name a full Estimator commit matching the tag")
    want = {name: candidate[name] for name in [*INSTALLERS.values(), *SIDECARS]}
    if result.get("assets") != want:
        fail("the preflight checked different installer bytes than this candidate (run it after signing)")
    print(f"release-check: preflight run {run.get('id')} binds {tag} at Estimator {estimator}")


def check(draft: Path, verified: Path, candidate_dir: Path, repo: str, tag: str, key_file: Path, previous: Path) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    candidate = load(candidate_dir / "candidate.json")
    estimator = load(candidate_dir / "preflight-result.json").get("estimator_commit")
    if not (isinstance(estimator, str) and COMMIT.fullmatch(estimator) and estimator.startswith(commit8_of(tag))):
        fail("no bound full Estimator commit")
    names = sorted(p.name for p in draft.iterdir())
    if names != EXPECTED or sorted(candidate) != EXPECTED:
        fail(f"the draft must hold exactly {' '.join(EXPECTED)}, not {' '.join(names)}")
    for name in EXPECTED:
        if sha256(draft / name) != candidate[name]:
            fail(f"{name} is not the frozen candidate's")
    signed = {}
    for system, name in INSTALLERS.items():
        if first_word(verified / f"{name}.sha256") != candidate[name]:
            fail(f"{name} is not the file the {system} check verified")
        if first_word(draft / f"{name}.sha256") != candidate[name]:
            fail(f"{name}.sha256 on the draft does not match {name}")
        flag = (verified / f"{name}.signed").read_text().strip() if (verified / f"{name}.signed").exists() else ""
        if flag not in ("0", "1"):
            fail(f"the {system} check recorded no signature result")
        signed[system] = flag == "1"

    note_bytes = (draft / NOTE).read_bytes()
    try:
        signature = base64.b64decode((draft / SIG).read_text(encoding="ascii").strip(), validate=True)
        key = base64.b64decode(key_file.read_text(encoding="ascii").strip(), validate=True)
        Ed25519PublicKey.from_public_bytes(key).verify(signature, note_bytes)
    except (InvalidSignature, ValueError, UnicodeDecodeError):
        fail("latest.json.sig is not a valid signature of latest.json by the trusted update key")
    note = load(draft / NOTE)
    if not isinstance(note, dict) or set(note) - {"sequence", *INSTALLERS} or "windows" not in note:
        fail("latest.json must hold sequence, windows and optionally mac/linux, nothing else")
    sequence = note.get("sequence")
    before = load(previous).get("sequence") if isinstance(load(previous), dict) else None
    if type(sequence) is not int or type(before) is not int or sequence <= before:
        fail(f"latest.json sequence {sequence!r} is not an integer above the current Latest's ({before!r})")
    for system, entry in note.items():
        if system == "sequence":
            continue
        name = INSTALLERS[system]
        url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
        if not isinstance(entry, dict) or set(entry) != {"commit", "url", "bytes", "sha256"}:
            fail(f"latest.json {system} must hold exactly commit, url, bytes and sha256")
        if entry["url"] != url:
            fail(f"latest.json {system} url is not {url}")
        if entry["commit"] != estimator:
            fail(f"latest.json {system} commit is not the preflight's full commit {estimator}")
        size = entry["bytes"]
        if type(size) is not int or not 0 < size <= SETUP_BYTES or size != (draft / name).stat().st_size:
            fail(f"latest.json {system} bytes is not the integer size of {name}")
        if entry["sha256"] != candidate[name]:
            fail(f"latest.json {system} sha256 is not the verified {name}")
        if system == "mac" and not signed["mac"]:
            fail("latest.json offers a Mac update, but the macOS check did not verify a signed, notarized DMG")
    print(f"release-check: {tag} sequence {sequence}: the frozen candidate, verified and signed exactly")


def digests(candidate_json: Path, assets_json: Path, state: str) -> None:
    want = load(candidate_json)
    release = load(assets_json)
    if release.get("isDraft") is not (state == "draft"):
        fail(f"the release is not {state}")
    have = asset_digests(release)
    if have != want:
        changed = sorted(set(have) ^ set(want) | {n for n in set(have) & set(want) if have[n] != want[n]})
        fail(f"the release's assets changed after they were checked: {' '.join(changed)}")
    print(f"release-check: GitHub's digests of all {len(want)} assets match the frozen candidate ({state})")


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["freeze"] and len(args) == 3:
        freeze(Path(args[1]), Path(args[2]))
    elif args[:1] == ["preflight"] and len(args) == 6:
        preflight(Path(args[1]), Path(args[2]), Path(args[3]), args[4], args[5])
    elif args[:1] == ["check"] and len(args) == 8:
        check(Path(args[1]), Path(args[2]), Path(args[3]), args[4], args[5], Path(args[6]), Path(args[7]))
    elif args[:1] == ["digests"] and len(args) == 4 and args[3] in ("draft", "published"):
        digests(Path(args[1]), Path(args[2]), args[3])
    else:
        fail("usage: release-check.py freeze|preflight|check|digests ... (see the docstring)")


if __name__ == "__main__":
    main()
