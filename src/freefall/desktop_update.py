"""Windows preview feed. Never execute a URL or command supplied by a manifest."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CURRENT = 7
PUBLIC_KEY = "4b75ef7f57fd67b678667ec3357ee49762642200f791dad9f894748453d332ec"
BASE = "https://raw.githubusercontent.com/aliaftab-tech/Flare/windows-preview-downloads/"
LIMIT = 90 * 1024 * 1024


def payload(item):
    return json.dumps(item, sort_keys=True, separators=(",", ":")).encode("ascii")


def verify(raw):
    item = json.loads(raw)
    signature = bytes.fromhex(item.pop("signature"))
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY)).verify(signature, payload(item))
    if set(item) != {"preview", "size", "sha256"}:
        raise ValueError("Unknown release format")
    for key, maximum in (("preview", 999999), ("size", LIMIT)):
        if type(item[key]) is not int or not 0 < item[key] <= maximum:
            raise ValueError("Invalid release")
    if len(bytes.fromhex(item["sha256"])) != 32:
        raise ValueError("Invalid digest")
    return item


@contextmanager
def fetch(name):
    url = BASE + name
    with urlopen(url, timeout=25) as response:
        if response.url != url or response.status != 200:
            raise ValueError("Unexpected download origin")
        yield response


def download(item, target):
    digest = hashlib.sha256()
    remaining = item["size"]
    with fetch(f"Flare-Setup-Preview{item['preview']}.exe") as source, target.open("xb") as out:
        while chunk := source.read(128 * 1024):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Oversized installer")
            digest.update(chunk)
            out.write(chunk)
    if remaining or digest.hexdigest() != item["sha256"]:
        raise ValueError("Installer verification failed")


# Run outside the install directory so the Python runtime can be replaced.
RESTART = r"""
$ErrorActionPreference = 'Stop'
try {
    $app = Get-Process -Id ([int]$env:FLARE_PID) -ErrorAction SilentlyContinue
    if ($app -and !$app.WaitForExit(45000)) { throw 'Still running' }
    Start-Sleep -Seconds 2
    if ((Get-FileHash -LiteralPath $env:FLARE_FILE -Algorithm SHA256).Hash -ne $env:FLARE_HASH) { throw 'Invalid file' }
    $result = Start-Process -FilePath $env:FLARE_FILE -ArgumentList '/S' -Wait -PassThru
    if ($result.ExitCode -ne 0) { throw 'Setup failed' }
    Start-Process -FilePath $env:FLARE_APP -WorkingDirectory (Split-Path $env:FLARE_APP)
} catch {
    (New-Object -ComObject WScript.Shell).Popup('Flare update failed. Please reopen Flare or rerun Setup.', 0, 'Flare', 16)
} finally {
    Remove-Item -LiteralPath $env:FLARE_FILE -Force -ErrorAction SilentlyContinue
}
"""


def launch(target, digest, pid):
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = dict(os.environ, FLARE_PID=str(pid), FLARE_FILE=str(target), FLARE_HASH=digest,
               FLARE_APP=str(Path.cwd() / "bin/freefall-desktop.exe"))
    subprocess.Popen(
        [str(powershell), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", RESTART],
        cwd=target.parent, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def update(requested, pid):
    with fetch("latest.json") as response:
        item = verify(response.read(4097))
    if item["preview"] <= CURRENT:
        return ""
    version = f"0.4.1-preview.{item['preview']}"
    if not requested:
        return version
    if requested != version:
        raise ValueError("Release changed since notification")
    folder = Path(tempfile.mkdtemp(prefix="Flare-"))
    target = folder / "Setup.exe"
    try:
        download(item, target)
        launch(target, item["sha256"], pid)
    except Exception:
        target.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return "ready"


if __name__ == "__main__":
    print(update(sys.argv[1], int(sys.argv[2])))
