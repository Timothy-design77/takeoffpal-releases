#!/usr/bin/env python3
"""Helpers for the Windows Artifact Signing workflow.

Never print environment values or file contents that might hold secrets.
Output always ends lines with LF, also on Windows, because Git Bash keeps a
CR in $(...) captures (a "required\r" policy once compared as optional).
Callers still strip CR at the shell boundary.
Subcommands exit 0 on success. `ready` reads presence flags only
(HAS_<NAME>=true, never the values) and exits 0 when one signer (Azure or
eSigner) is fully set, 2 when no signer value is (signing is skipped), and
1 when a signer is only partly set or both are.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

REQUIRED_ENV = (
    "AZURE_CLIENT_ID",
    "AZURE_TENANT_ID",
    "AZURE_SUBSCRIPTION_ID",
    "AZURE_ARTIFACT_SIGNING_ACCOUNT",
    "AZURE_ARTIFACT_SIGNING_PROFILE",
    "AZURE_ARTIFACT_SIGNING_ENDPOINT",
)


def die(message: str, code: int = 1) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(code)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def present(name: str) -> bool:
    """Presence flags only: the workflow passes HAS_<NAME>: ${{ secrets.<NAME> != '' }}, never the value."""
    return os.environ.get("HAS_" + name, "").strip().lower() == "true"


ESIGNER_ENV = ("ES_USERNAME", "ES_PASSWORD", "ES_CREDENTIAL_ID", "ES_TOTP_SECRET")
SIGNERS = {"azure": REQUIRED_ENV, "esigner": ESIGNER_ENV}


def cmd_ready(_args: list[str]) -> None:
    """0 and a last line `provider=azure|esigner`: one signer has every value set. 2: no signer value is set (sign
    nothing, as today). 1: a signer is only partly set, or both are: a configuration error, never a reason to ship
    unsigned. Reads presence flags only and prints only names."""
    complete = []
    for provider, names in SIGNERS.items():
        missing = [name for name in names if not present(name)]
        if not missing:
            complete.append(provider)
        elif len(missing) != len(names):
            die(f"Some {provider} signing values are set but these are not: " + ", ".join(missing)
                + f". Set all {len(names)} or none.")
    if not complete:
        print("No signing values are set; leaving the unsigned installer in place.")
        raise SystemExit(2)
    if len(complete) > 1:
        die("Both Azure and eSigner signing values are set; remove one signer's values.")
    print(f"{complete[0]} signing values are present.")
    print(f"provider={complete[0]}")


POLICY = Path(__file__).resolve().parent / "signing-policy.json"
# Installers that may ship unsigned, and only by an exception naming the exact tag and SHA-256 (Tim's approval).
UNSIGNED_OK = {"TakeoffPal-Setup.exe": "windows", "TakeoffPal-Mac-arm64.dmg": "mac"}


def load_policy() -> dict:
    """signing-policy.json, validated: anything unexpected is an error, never a default."""
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    for system in ("windows", "mac"):
        if policy.get(system) not in ("required", "optional"):
            die(f"signing-policy.json {system} must be exactly required or optional")
    signer = policy.get("signer")
    if not isinstance(signer, str) or not signer or signer != signer.strip() or any(c in signer for c in "\r\n\t"):
        die("signing-policy.json signer must be a non-empty name without surrounding spaces")
    pins = policy.get("windows_thumbprints")
    if not isinstance(pins, list) or any(
            not isinstance(p, str) or len(p) != 40 or any(c not in "0123456789ABCDEF" for c in p) for p in pins):
        die("signing-policy.json windows_thumbprints must be a list of 40-character uppercase SHA-1 thumbprints")
    if policy["windows"] == "required" and not pins:
        die("signing-policy.json requires Windows signing but pins no certificate thumbprint")
    team = policy.get("apple_team_id", "")
    if not isinstance(team, str) or (team and not re.fullmatch(r"[A-Z0-9]{10}", team)):
        die("signing-policy.json apple_team_id must be empty or a 10-character Team ID")
    if policy["mac"] == "required" and not team:
        die("signing-policy.json requires Mac signing but pins no Apple Team ID")
    exceptions = policy.get("unsigned_exceptions")
    if not isinstance(exceptions, list):
        die("signing-policy.json unsigned_exceptions must be a list")
    for entry in exceptions:
        if (not isinstance(entry, dict) or not isinstance(entry.get("tag"), str)
                or not re.fullmatch(r"v[0-9][^-]*(-[A-Za-z0-9.]+)?-[0-9a-f]{8}", entry["tag"])
                or not set(entry) - {"tag"} or set(entry) - {"tag", *UNSIGNED_OK}
                or any(not re.fullmatch(r"[0-9a-f]{64}", str(entry[k])) for k in set(entry) - {"tag"})):
            die("each signing-policy.json unsigned_exceptions entry is {tag, <installer name>: <sha256>, ...}")
    return policy


def cmd_policy(_args: list[str]) -> None:
    """Print signing-policy.json's rule for a system ("required" or "optional"), its "signer" name, or the
    comma-separated approved Windows certificate thumbprints."""
    if len(_args) != 1 or _args[0] not in ("windows", "mac", "signer", "thumbprints"):
        die("usage: windows-sign-tools.py policy windows|mac|signer|thumbprints")
    policy = load_policy()
    if _args[0] == "thumbprints":
        print(",".join(policy["windows_thumbprints"]))
    else:
        print(policy[_args[0]])


def cmd_exception(_args: list[str]) -> None:
    """exit 0: signing-policy.json allows exactly this unsigned file for this tag (its system is "optional" and an
    unsigned_exceptions entry names the tag and the file's SHA-256). exit 3: it does not. exit 1: bad input."""
    if len(_args) != 3 or _args[0] not in UNSIGNED_OK:
        die("usage: windows-sign-tools.py exception <installer name> <tag> <file>")
    name, tag, path = _args[0], _args[1].strip(), Path(_args[2])
    policy = load_policy()
    digest = sha256_file(path)
    allowed = policy[UNSIGNED_OK[name]] == "optional" and any(
        entry["tag"] == tag and entry.get(name) == digest for entry in policy["unsigned_exceptions"])
    if not allowed:
        print(f"no unsigned exception for {name} {digest} in {tag}")
        raise SystemExit(3)
    print(f"unsigned exception approved for {name} {digest} in {tag}")


def cmd_commit_from_tag(_args: list[str]) -> None:
    """v<version>-<commit8> -> commit8: the Estimator commit the draft's installers were built from."""
    if len(_args) != 1:
        die("usage: windows-sign-tools.py commit-from-tag <tag>")
    commit = _args[0].rsplit("-", 1)[-1]
    if len(commit) != 8 or any(c not in "0123456789abcdef" for c in commit):
        die("the tag must end in -<8 lowercase hex digits> (the Estimator commit)")
    print(commit)


def cmd_check_sha(_args: list[str]) -> None:
    """<file> matches its .sha256 sidecar, and, when given, the approved digest of the reviewed build."""
    if len(_args) not in (1, 2):
        die("usage: windows-sign-tools.py check-sha <file> [approved-sha256]")
    path = Path(_args[0])
    expected = path.with_name(path.name + ".sha256")
    if not path.is_file() or not expected.is_file():
        die(f"missing {path.name} or its .sha256")
    listed = expected.read_text().split()[0]
    actual = sha256_file(path)
    if listed.lower() != actual.lower():
        die(f"{path.name} does not match its .sha256")
    if len(_args) == 2 and _args[1].strip().lower() != actual.lower():
        die(f"{path.name} is not the approved build (its SHA-256 differs from the approved one)")
    print(f"{path.name} matches its .sha256")


def cmd_write_sha(_args: list[str]) -> None:
    if len(_args) != 1:
        die("usage: windows-sign-tools.py write-sha <file>")
    path = Path(_args[0])
    digest = sha256_file(path)
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n")
    print(f"wrote {path.name}.sha256")


def cmd_find_build(_args: list[str]) -> None:
    if len(_args) != 1:
        die("usage: windows-sign-tools.py find-build <extract-dir>")
    root = Path(_args[0])
    matches = sorted(root.rglob("build-manifest.json"))
    if not matches:
        die("no build-manifest.json in the extracted installer")
    if len(matches) > 1:
        die(f"expected one build-manifest.json, found {len(matches)}")
    print(matches[0].parent)


def cmd_manifest_commit(_args: list[str]) -> None:
    """The unpacked build's build-manifest.json names the same Estimator commit as the tag."""
    if len(_args) != 2:
        die("usage: windows-sign-tools.py manifest-commit <build-dir> <commit8>")
    manifest = json.loads((Path(_args[0]) / "build-manifest.json").read_text(encoding="utf-8"))
    source = manifest.get("source_commit")
    if not isinstance(source, str) or len(source) != 40 or not source.startswith(_args[1]):
        die("build-manifest.json source_commit does not match the tag's commit")
    print(source)


def cmd_update_manifest(_args: list[str]) -> None:
    if len(_args) != 1:
        die("usage: windows-sign-tools.py update-manifest <build-dir>")
    build = Path(_args[0])
    manifest_path = build / "build-manifest.json"
    if not manifest_path.is_file():
        die("build-manifest.json is missing")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files")
    if not isinstance(files, dict):
        die("build-manifest.json has no files object")
    updated = 0
    for name, entry in files.items():
        path = build / name
        if not path.is_file():
            die(f"manifest names a missing file: {name}")
        digest = sha256_file(path)
        size = path.stat().st_size
        if not isinstance(entry, dict):
            die(f"manifest entry for {name} is not an object")
        if entry.get("sha256", "").lower() != digest.lower() or entry.get("bytes") != size:
            entry["sha256"] = digest
            entry["bytes"] = size
            updated += 1
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"updated {updated} build-manifest.json hashes")


def cmd_check_latest(_args: list[str]) -> None:
    if len(_args) != 2:
        die("usage: windows-sign-tools.py check-latest <latest.json or -> <setup.exe.sha256>")
    latest_arg, sha_path = _args
    sha = Path(sha_path).read_text().split()[0]
    if latest_arg == "-":
        print("no latest.json on the draft; signed sha256 can be stamped later")
        return
    path = Path(latest_arg)
    if not path.is_file():
        die("latest.json path does not exist")
    note = json.loads(path.read_text(encoding="utf-8"))
    windows = note.get("windows")
    if not isinstance(windows, dict) or "sha256" not in windows:
        die("latest.json has no windows.sha256")
    if windows["sha256"].lower() != sha.lower():
        die(
            "latest.json windows.sha256 no longer matches the signed Setup.exe. "
            "Regenerate latest.json and latest.json.sig from the signed installer "
            "before running ship.yml. The signed Setup.exe and its .sha256 are already on the draft."
        )
    print("latest.json windows.sha256 matches the signed installer")


def cmd_version_from_tag(_args: list[str]) -> None:
    if len(_args) != 1:
        die("usage: windows-sign-tools.py version-from-tag <tag>")
    tag = _args[0]
    if tag.startswith("v") and len(tag) > 1 and tag[1].isdigit():
        tag = tag[1:]
    if not tag:
        die("empty version")
    print(tag)


def main() -> None:
    sys.stdout.reconfigure(newline="\n")
    sys.stderr.reconfigure(newline="\n")
    if len(sys.argv) < 2:
        die(
            "usage: windows-sign-tools.py "
            "ready|policy|exception|commit-from-tag|check-sha|manifest-commit|write-sha|find-build|update-manifest|check-latest|version-from-tag ..."
        )
    commands = {
        "ready": cmd_ready,
        "policy": cmd_policy,
        "exception": cmd_exception,
        "commit-from-tag": cmd_commit_from_tag,
        "check-sha": cmd_check_sha,
        "manifest-commit": cmd_manifest_commit,
        "write-sha": cmd_write_sha,
        "find-build": cmd_find_build,
        "update-manifest": cmd_update_manifest,
        "check-latest": cmd_check_latest,
        "version-from-tag": cmd_version_from_tag,
    }
    name = sys.argv[1]
    if name not in commands:
        die(f"unknown command {name}")
    commands[name](sys.argv[2:])


if __name__ == "__main__":
    main()
