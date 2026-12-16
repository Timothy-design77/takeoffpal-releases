"""Generate Ed25519 keys and sign private E2E records (<platform>.json) or human-signoff.json.

    uv run --no-project --with cryptography==50.0.1 python -I .github/sign-e2e.py key <private-key-file>
    uv run --no-project --with cryptography==50.0.1 python -I .github/sign-e2e.py sign <record.json> --key <private-key-file>

Keep private keys off public repositories and off build runners; record ONLY the printed public_key in
.github/signing-policy.json under e2e_tester_keys (VM test agents) or human_reviewer_keys (human reviewers).
"""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Generate Ed25519 keys or sign E2E/sign-off JSON records.')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('key').add_argument('key_file', type=Path)
    s = sub.add_parser('sign')
    s.add_argument('record', type=Path)
    s.add_argument('--key', type=Path, required=True)
    args = parser.parse_args(argv)

    if args.cmd == 'key':
        if args.key_file.exists():
            raise SystemExit(f'{args.key_file} already exists; refusing to overwrite.')
        priv = Ed25519PrivateKey.generate()
        args.key_file.parent.mkdir(parents=True, exist_ok=True)
        args.key_file.write_text(base64.b64encode(priv.private_bytes_raw()).decode() + '\n', encoding='utf-8')
        args.key_file.chmod(0o600)
        pub = base64.b64encode(priv.public_key().public_bytes_raw()).decode()
        print(json.dumps({'key': str(args.key_file), 'public_key': pub}))
        return 0

    priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(args.key.read_text(encoding='utf-8').strip(), validate=True))
    raw = args.record.read_bytes()
    sig_path = args.record.with_suffix(args.record.suffix + '.sig')
    sig_path.write_text(base64.b64encode(priv.sign(raw)).decode() + '\n', encoding='utf-8')
    print(json.dumps({'signed': str(args.record), 'signature': str(sig_path)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
