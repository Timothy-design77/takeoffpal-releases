#!/usr/bin/env python3
"""Owner-only legacy update-note signing and escrow restore check. Run by Tim on his own computer, never by a bot or in
CI (ops plan §3.4, signing/TIM-STEPS.md). Needs Python 3.12 and `cryptography` (pip install cryptography==46.0.3).

  owner-sign-note.py challenge <legacy key file>
      Escrow restore proof: checks the key is the one every shipped build trusts (pinned public key below), signs an
      unpublished challenge and verifies it. Prints only fingerprints. Nothing is written.
  owner-sign-note.py note <legacy key file> <release.json> <preflight-result.json> <sequence> <out folder>
      For one approved pre-bridge release: builds latest.json exactly as Estimator's ship/update_note.py does, from the
      draft's asset sizes and GitHub digests (release.json = `gh release view <tag> --json tagName,isDraft,assets`) and
      the passing preflight result (its full commit and installer digests), prints every digest and the exact note
      bytes, signs only after Tim types the tag, verifies the signature with the pinned key, and writes latest.json and
      latest.json.sig to <out folder> for upload. A mac entry is added only with --mac (a signed, notarized DMG).
The key file is the base64 raw Ed25519 private key from the offline escrow. It is read, never copied or printed.
"""
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

# The public key every shipped build trusts, from this checkout (AG5S/b6F...22U=, fingerprint 91d357bf...0d8a).
PINNED = (Path(__file__).resolve().parents[1] / ".github/update-public-key.txt").read_text().strip()
REPO = "Timothy-design77/takeoffpal-releases"
INSTALLERS = {"windows": "TakeoffPal-Setup.exe", "mac": "TakeoffPal-Mac-arm64.dmg",
              "linux": "TakeoffPal-Linux-x86_64.AppImage"}


def fail(message):
    print(f"owner-sign-note: {message}", file=sys.stderr)
    raise SystemExit(1)


def key_from(path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    try:
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(Path(path).read_text().strip(), validate=True))
    except (OSError, ValueError):
        fail("the key file is missing or not a base64 Ed25519 private key")
    public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    if public != PINNED:
        fail("this key is not the update key the shipped builds trust")
    return key


def fingerprint(public_b64):
    return hashlib.sha256(base64.b64decode(public_b64)).hexdigest()


def verify(data, signature):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    Ed25519PublicKey.from_public_bytes(base64.b64decode(PINNED)).verify(signature, data)


def challenge(key_path):
    key = key_from(key_path)
    data = b"takeoffpal escrow restore challenge, never a note: " + os.urandom(16).hex().encode()
    verify(data, key.sign(data))
    print(f"OK: the escrow key is the trusted update key (fingerprint {fingerprint(PINNED)}) and it signs.")


def note(key_path, release_path, preflight_path, sequence, out, mac):
    key = key_from(key_path)
    release, result = json.loads(Path(release_path).read_text()), json.loads(Path(preflight_path).read_text())
    tag = release.get("tagName", "")
    if release.get("isDraft") is not True or result.get("result") != "pass" or result.get("tag") != tag:
        fail("release.json must be the draft and preflight-result.json a pass for the same tag")
    commit = result.get("estimator_commit", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not commit.startswith(tag.rsplit("-", 1)[-1]):
        fail("the preflight result has no full commit matching the tag")
    assets = {a["name"]: a for a in release.get("assets", [])}
    if "latest.json" in assets or "latest.json.sig" in assets:
        fail("the draft already holds a note")
    body = {"sequence": int(sequence)}
    for system, name in INSTALLERS.items():
        if system == "mac" and not mac:
            continue
        asset = assets.get(name) or fail(f"the draft has no {name}")
        digest = str(asset.get("digest", "")).removeprefix("sha256:")
        if digest != result.get("assets", {}).get(name):
            fail(f"{name} on the draft is not what the preflight checked")
        body[system] = {"commit": commit, "url": f"https://github.com/{REPO}/releases/download/{tag}/{name}",
                        "bytes": int(asset["size"]), "sha256": digest}
    data = (json.dumps(body, indent=2) + "\n").encode()  # byte-for-byte the format of ship/update_note.py note
    print(f"Release {tag}, sequence {sequence}, Estimator {commit}")
    for system, entry in body.items():
        if system != "sequence":
            print(f"  {INSTALLERS[system]}: {entry['bytes']} bytes, SHA-256 {entry['sha256']}")
    print("Note to sign (exact bytes):\n" + data.decode())
    if input(f"Type the tag ({tag}) to sign exactly this, anything else to stop: ").strip() != tag:
        fail("not signed")
    signature = key.sign(data)
    verify(data, signature)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "latest.json").write_bytes(data)
    (out / "latest.json.sig").write_text(base64.b64encode(signature).decode() + "\n")
    print(f"Signed and verified. Upload {out / 'latest.json'} and {out / 'latest.json.sig'} to the draft.")


def main():
    args = sys.argv[1:]
    mac = "--mac" in args
    args = [a for a in args if a != "--mac"]
    if args[:1] == ["challenge"] and len(args) == 2:
        challenge(args[1])
    elif args[:1] == ["note"] and len(args) == 6 and args[4].isdigit():
        note(args[1], args[2], args[3], args[4], args[5], mac)
    else:
        fail("usage: owner-sign-note.py challenge <key> | note <key> <release.json> <preflight-result.json> <sequence> <out> [--mac]")


if __name__ == "__main__":
    main()
