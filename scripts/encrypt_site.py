#!/usr/bin/env python3
"""
Zero-Backend AES-256-GCM + PBKDF2-SHA256 Static Site Encryptor for GitHub Pages.
Compresses and encrypts `report_data.json` into `dist/data/vault.enc.json` so
the site can be safely hosted on FREE public GitHub Pages with password protection
and zero server costs.
"""

from __future__ import annotations
import argparse
import base64
import datetime as dt
import gzip
import json
import os
import secrets
import shutil
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

KDF_ITERATIONS = 600_000


def encrypt_payload(raw_bytes: bytes, password: str) -> dict[str, object]:
    salt = secrets.token_bytes(16)
    iv = secrets.token_bytes(12)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    key = kdf.derive(password.encode("utf-8"))
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(iv, gz_bytes, None)
    return {
        "v": 1,
        "alg": "AES-256-GCM",
        "kdf": "PBKDF2-SHA256",
        "iter": KDF_ITERATIONS,
        "gzip": True,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ciphertext).decode("ascii"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build encrypted static site for GitHub Pages")
    parser.add_argument("--web-dir", default="web", help="Frontend source directory")
    parser.add_argument("--data", default="data/report_data.json", help="Input report JSON")
    parser.add_argument("--out", default="dist", help="Output static directory")
    parser.add_argument("--password", default="", help="Site password (or env SITE_PASSWORD)")
    parser.add_argument("--github-repo", default="", help="Optional owner/repo for Actions refresh link")
    parser.add_argument("--allow-plain-dev", action="store_true", help="Also copy unencrypted JSON for local dev ONLY")
    args = parser.parse_args()

    password = args.password or os.environ.get("SITE_PASSWORD", "").strip()
    if not password:
        print("ERROR: SITE_PASSWORD is required to build encrypted GitHub Pages output.", file=sys.stderr)
        return 1

    data_path = Path(args.data)
    if not data_path.exists():
        print(f"ERROR: report JSON not found: {data_path}", file=sys.stderr)
        return 1

    web_dir = Path(args.web_dir)
    out_dir = Path(args.out)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(web_dir, out_dir)

    raw_bytes = data_path.read_bytes()
    meta_preview = json.loads(raw_bytes.decode("utf-8")).get("meta", {})
    vault = encrypt_payload(raw_bytes, password)
    vault["built_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    vault["snapshot_label"] = meta_preview.get("snapshot_label", "")
    vault["data_mode"] = meta_preview.get("data_mode", "")
    vault["github_repo"] = args.github_repo or os.environ.get("GITHUB_REPOSITORY", "")

    out_data_dir = out_dir / "data"
    out_data_dir.mkdir(parents=True, exist_ok=True)
    vault_path = out_data_dir / "vault.enc.json"
    vault_path.write_text(json.dumps(vault, ensure_ascii=False), encoding="utf-8")

    # Add .nojekyll so GitHub Pages serves everything cleanly
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    if args.allow_plain_dev:
        shutil.copy2(data_path, out_data_dir / "report_data.json")

    raw_kb = len(raw_bytes) / 1024
    enc_kb = vault_path.stat().st_size / 1024
    print(f"Built encrypted dist/ -> {vault_path} ({raw_kb:,.1f} KB JSON -> {enc_kb:,.1f} KB encrypted+gzipped)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
