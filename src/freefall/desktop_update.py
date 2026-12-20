"""Windows auto-updater for Flare (GitHub Releases + legacy Ed25519 preview feed).

Security guarantees:
- Never executes a URL or command from an untrusted host; all release downloads
  are strictly pinned to `aliaftab-tech/Flare` over HTTPS.
- Every downloaded installer is verified against its exact SHA-256 digest from
  `SHA256SUMS.txt` (or Ed25519-signed `latest.json` for preview feeds) before
  launching, and verified a second time right before silent `/S` execution.
- Strict semantic version ordering prevents downgrades.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CURRENT = 7
PUBLIC_KEY = "4b75ef7f57fd67b678667ec3357ee49762642200f791dad9f894748453d332ec"
BASE = "https://raw.githubusercontent.com/aliaftab-tech/Flare/windows-preview-downloads/"
GITHUB_OWNER = "aliaftab-tech"
GITHUB_REPO = "Flare"
GITHUB_API_LATEST = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
GITHUB_DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/"
LIMIT = 120 * 1024 * 1024
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_SHA_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def payload(item):
    return json.dumps(item, sort_keys=True, separators=(",", ":")).encode("ascii")


def parse_semver(text: str) -> tuple[int, int, int] | None:
    m = _SEMVER_RE.match((text or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def parse_sha256_sums(text: str, filename: str) -> str | None:
    """Return the lowercase 64-hex SHA-256 digest matching `filename` in SHA256SUMS.txt."""
    want = filename.strip().lower()
    for line in (text or "").splitlines():
        m = _SHA_LINE_RE.match(line.strip())
        if m and Path(m.group(2).strip()).name.lower() == want:
            return m.group(1).lower()
    return None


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


@contextmanager
def fetch_github(url: str, *, accept: str = "application/octet-stream"):
    if not (url == GITHUB_API_LATEST or url.startswith(GITHUB_DOWNLOAD_PREFIX)):
        raise ValueError("Untrusted release URL")
    req = Request(
        url,
        headers={
            "User-Agent": "Flare-Windows-Updater/1.0",
            "Accept": accept,
        },
    )
    with urlopen(req, timeout=30) as response:
        if response.status != 200:
            raise ValueError(f"GitHub HTTP {response.status}")
        # GitHub release downloads redirect to objects.githubusercontent.com / release-assets.githubusercontent.com
        final = getattr(response, "url", url) or url
        if not final.startswith(
            (
                "https://api.github.com/",
                "https://github.com/",
                "https://objects.githubusercontent.com/",
                "https://release-assets.githubusercontent.com/",
            )
        ):
            raise ValueError("Unexpected download redirect host")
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


def download_verified(url: str, expected_sha256: str, target: Path) -> None:
    digest = hashlib.sha256()
    total = 0
    with fetch_github(url) as source, target.open("xb") as out:
        while chunk := source.read(128 * 1024):
            total += len(chunk)
            if total > LIMIT:
                raise ValueError("Oversized installer")
            digest.update(chunk)
            out.write(chunk)
    if total == 0 or digest.hexdigest().lower() != expected_sha256.lower():
        raise ValueError("Installer SHA-256 verification failed")


# Run outside the install directory so the Python runtime and executable can be replaced cleanly.
RESTART = r"""
$ErrorActionPreference = 'Stop'
try {
    $app = Get-Process -Id ([int]$env:FLARE_PID) -ErrorAction SilentlyContinue
    if ($app -and !$app.WaitForExit(45000)) { throw 'Still running' }
    Start-Sleep -Seconds 2
    if ((Get-FileHash -LiteralPath $env:FLARE_FILE -Algorithm SHA256).Hash.ToLowerInvariant() -ne $env:FLARE_HASH.ToLowerInvariant()) { throw 'Invalid file' }
    $result = Start-Process -FilePath $env:FLARE_FILE -ArgumentList '/S' -Wait -PassThru
    if ($result.ExitCode -ne 0) { throw 'Setup failed' }
    if (Test-Path -LiteralPath $env:FLARE_APP) {
        Start-Process -FilePath $env:FLARE_APP -WorkingDirectory (Split-Path -Parent $env:FLARE_APP)
    }
} catch {
    (New-Object -ComObject WScript.Shell).Popup('Flare update failed. Please reopen Flare or rerun Setup.', 0, 'Flare', 16)
} finally {
    Remove-Item -LiteralPath $env:FLARE_FILE -Force -ErrorAction SilentlyContinue
}
"""


def launch(target, digest, pid):
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    app_exe = os.environ.get("FLARE_APP_EXE") or str(Path.cwd() / "bin/freefall-desktop.exe")
    env = dict(
        os.environ,
        FLARE_PID=str(pid),
        FLARE_FILE=str(target),
        FLARE_HASH=digest,
        FLARE_APP=app_exe,
    )
    subprocess.Popen(
        [str(powershell), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", RESTART],
        cwd=target.parent,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def update_github_release(requested: str, pid: int, current_version: str) -> str:
    cur_ver = parse_semver(current_version)
    if cur_ver is None:
        raise ValueError(f"Invalid current version: {current_version!r}")
    with fetch_github(GITHUB_API_LATEST, accept="application/vnd.github+json") as resp:
        rel = json.loads(resp.read(128 * 1024))
    if rel.get("draft") or rel.get("prerelease"):
        return ""
    tag = str(rel.get("tag_name") or "").strip()
    next_ver = parse_semver(tag)
    if next_ver is None or next_ver <= cur_ver:
        return ""
    assets = rel.get("assets") or []
    setup_asset = next(
        (
            a
            for a in assets
            if str(a.get("name", "")).lower().endswith("-setup.exe")
            and str(a.get("browser_download_url", "")).startswith(GITHUB_DOWNLOAD_PREFIX)
        ),
        None,
    )
    sums_asset = next(
        (
            a
            for a in assets
            if str(a.get("name", "")).lower() == "sha256sums.txt"
            and str(a.get("browser_download_url", "")).startswith(GITHUB_DOWNLOAD_PREFIX)
        ),
        None,
    )
    if not setup_asset or not sums_asset:
        return ""
    version_label = f"v{next_ver[0]}.{next_ver[1]}.{next_ver[2]}"
    if not requested:
        return version_label
    if requested != version_label:
        raise ValueError("Release changed since notification")
    with fetch_github(sums_asset["browser_download_url"], accept="text/plain") as sresp:
        sums_text = sresp.read(32 * 1024).decode("utf-8", errors="replace")
    expected_hash = parse_sha256_sums(sums_text, setup_asset["name"])
    if not expected_hash:
        raise ValueError("Missing SHA-256 entry in SHA256SUMS.txt")
    folder = Path(tempfile.mkdtemp(prefix="Flare-"))
    target = folder / "Setup.exe"
    try:
        download_verified(setup_asset["browser_download_url"], expected_hash, target)
        launch(target, expected_hash, pid)
    except Exception:
        target.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass
        raise
    return "ready"


def update(requested, pid):
    app_ver = (os.environ.get("FLARE_APP_VERSION") or "").strip()
    if app_ver:
        return update_github_release(requested, pid, app_ver)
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
