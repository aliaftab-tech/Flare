"""Offline publisher. Keep the signing key outside Git and the download folder."""
import hashlib
import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from freefall.desktop_update import CURRENT, PUBLIC_KEY, payload

if __name__ == "__main__":
    key = Ed25519PrivateKey.from_private_bytes(Path(sys.argv[1]).read_bytes())
    if key.public_key().public_bytes_raw().hex() != PUBLIC_KEY:
        raise SystemExit("Wrong publisher key")
    folder = Path(sys.argv[2])
    data = (folder / f"Flare-Setup-Preview{CURRENT}.exe").read_bytes()
    item = dict(preview=CURRENT, size=len(data), sha256=hashlib.sha256(data).hexdigest())
    item["signature"] = key.sign(payload(item)).hex()
    (folder / "latest.json").write_text(json.dumps(item, indent=2) + "\n", encoding="ascii")
