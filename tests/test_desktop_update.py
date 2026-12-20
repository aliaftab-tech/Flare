import hashlib
import io
import json
from unittest.mock import Mock

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from freefall import desktop_update as update


@pytest.fixture
def feed(tmp_path, monkeypatch):
    monkeypatch.setattr(update, "CURRENT", 4)
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(update, "PUBLIC_KEY", key.public_key().public_bytes_raw().hex())
    monkeypatch.setattr(update.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(update, "launch", Mock())
    files = {}
    monkeypatch.setattr(update, "fetch", lambda name: io.BytesIO(files[name]))

    def release(number):
        data = b"example installer"
        item = dict(preview=number, size=len(data), sha256=hashlib.sha256(data).hexdigest())
        item["signature"] = key.sign(update.payload(item)).hex()
        files["latest.json"] = json.dumps(item).encode()
        files[f"Flare-Setup-Preview{number}.exe"] = data
        return files
    return release


def test_click_required(feed):
    feed(5)
    version = update.update("", 123)
    assert version == "0.4.1-preview.5"
    update.launch.assert_not_called()
    assert update.update(version, 123) == "ready"
    update.launch.assert_called_once()
    assert update.launch.call_args.args[0].read_bytes() == b"example installer"


@pytest.mark.parametrize("number", [3, 4])
def test_no_downgrade(feed, number):
    feed(number)
    assert update.update("", 123) == ""
    update.launch.assert_not_called()


def test_changed_release(feed):
    feed(6)
    with pytest.raises(ValueError):
        update.update("0.4.1-preview.5", 123)
    update.launch.assert_not_called()


def test_tampered_manifest(feed):
    files = feed(5)
    files["latest.json"] = files["latest.json"].replace(b'"preview": 5', b'"preview": 6')
    with pytest.raises(InvalidSignature):
        update.update("", 123)


@pytest.mark.parametrize("data", [b"", b"EXAMPLE INSTALLER", b"x" * 100])
def test_corrupt_download(feed, data, tmp_path):
    files = feed(5)
    files["Flare-Setup-Preview5.exe"] = data
    with pytest.raises(ValueError):
        update.update("0.4.1-preview.5", 123)
    assert not list(tmp_path.iterdir())
    update.launch.assert_not_called()
