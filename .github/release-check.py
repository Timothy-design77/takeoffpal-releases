#!/usr/bin/env python3
"""Ship's publish-time checks: the draft must be exactly the bytes the check legs verified, and its update note must be
one every installed build would take. Run with cryptography available (ship.yml: uv run --with cryptography==46.0.3).

  release-check.py check <draft-dir> <verified-dir> <repo> <tag> <public-key-file> <previous-latest.json or -> <approved>
      draft-dir     every asset downloaded from the draft, nothing else
      verified-dir  <installer>.sha256 files written by each check leg from the exact bytes it tested
      approved      written on success: {asset name: sha256} for all eight assets
  release-check.py digests <approved> <assets.json> draft|published
      assets.json   `gh release view --json isDraft,assets` right before (or after) publishing: GitHub's own sha256
                    digest of each asset must equal the approved set, so nothing was replaced in between.

The note is checked the way updates.py RemoteFeed takes it: Ed25519 over the exact note bytes with the public key every
build is stamped with, a sequence higher than the current Latest's, and for each system the exact tag url, size, sha256
and a commit matching the tag. Exit 0 = pass; any failure prints one line and exits 1.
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
EXPECTED = sorted([*INSTALLERS.values(), *(f"{n}.sha256" for n in INSTALLERS.values()), NOTE, SIG])
HEX64 = re.compile(r"[0-9a-f]{64}")


def fail(message: str) -> None:
    print(f"release-check: {message}", file=sys.stderr)
    raise SystemExit(1)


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


def check(draft: Path, verified: Path, repo: str, tag: str, key_file: Path, previous: str, approved: Path) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    names = sorted(p.name for p in draft.iterdir())
    if names != EXPECTED:
        fail(f"the draft must hold exactly {' '.join(EXPECTED)}, not {' '.join(names)}")
    commit8 = tag.rsplit("-", 1)[-1]
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        fail("the tag must end in -<commit8>")
    digests = {}
    for system, name in INSTALLERS.items():
        actual = sha256(draft / name)
        if first_word(verified / f"{name}.sha256") != actual:
            fail(f"{name} on the draft is not the file the {system} check verified")
        if first_word(draft / f"{name}.sha256") != actual:
            fail(f"{name}.sha256 on the draft does not match {name}")
        digests[name] = actual

    note_bytes = (draft / NOTE).read_bytes()
    try:
        signature = base64.b64decode((draft / SIG).read_text(encoding="ascii").strip(), validate=True)
        key = base64.b64decode(key_file.read_text(encoding="ascii").strip(), validate=True)
        Ed25519PublicKey.from_public_bytes(key).verify(signature, note_bytes)
    except (InvalidSignature, ValueError, UnicodeDecodeError):
        fail("latest.json.sig is not a valid signature of latest.json by the trusted update key")
    try:
        note = json.loads(note_bytes)
    except ValueError:
        fail("latest.json is not JSON")
    if not isinstance(note, dict) or set(note) - {"sequence", *INSTALLERS} or "windows" not in note:
        fail("latest.json must hold sequence, windows and optionally mac/linux, nothing else")
    sequence = note.get("sequence")
    if type(sequence) is not int:
        fail("latest.json sequence is not an integer")
    if previous != "-":
        before = json.loads(Path(previous).read_bytes()).get("sequence")
        if type(before) is not int or sequence <= before:
            fail(f"latest.json sequence {sequence} is not higher than the current Latest's ({before})")
    for system, entry in note.items():
        if system == "sequence":
            continue
        name = INSTALLERS[system]
        url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
        if not isinstance(entry, dict) or set(entry) != {"commit", "url", "bytes", "sha256"}:
            fail(f"latest.json {system} must hold exactly commit, url, bytes and sha256")
        if entry["url"] != url:
            fail(f"latest.json {system} url is not {url}")
        if not (isinstance(entry["commit"], str) and re.fullmatch(r"[0-9a-f]{40}", entry["commit"])
                and entry["commit"].startswith(commit8)):
            fail(f"latest.json {system} commit does not match the tag's {commit8}")
        if entry["bytes"] != (draft / name).stat().st_size:
            fail(f"latest.json {system} bytes is not the size of {name}")
        if entry["sha256"] != digests[name]:
            fail(f"latest.json {system} sha256 is not the verified {name}")
    approved.write_text(json.dumps({name: sha256(draft / name) for name in EXPECTED}, indent=2) + "\n")
    print(f"release-check: {tag} sequence {sequence}: assets are the verified bytes and the note is signed and exact")


def digests(approved: Path, assets_json: Path, state: str) -> None:
    want = json.loads(approved.read_text())
    release = json.loads(assets_json.read_text())
    if release.get("isDraft") is not (state == "draft"):
        fail(f"the release is not {state}")
    have = {}
    for asset in release.get("assets", []):
        digest = str(asset.get("digest", ""))
        if not digest.startswith("sha256:"):
            fail(f"GitHub reports no sha256 digest for {asset.get('name')}")
        have[asset["name"]] = digest.removeprefix("sha256:")
    if have != want:
        changed = sorted(set(have) ^ set(want) | {n for n in set(have) & set(want) if have[n] != want[n]})
        fail(f"the release's assets changed after they were checked: {' '.join(changed)}")
    print(f"release-check: GitHub's digests of all {len(want)} assets match the checked bytes ({state})")


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["check"] and len(args) == 8:
        check(Path(args[1]), Path(args[2]), args[3], args[4], Path(args[5]), args[6], Path(args[7]))
    elif args[:1] == ["digests"] and len(args) == 4 and args[3] in ("draft", "published"):
        digests(Path(args[1]), Path(args[2]), args[3])
    else:
        fail("usage: release-check.py check ... | digests <approved> <assets.json> draft|published (see the docstring)")


if __name__ == "__main__":
    main()
