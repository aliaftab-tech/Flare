"""Validate the exact dependency set before and after the Windows MSI build."""
import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS_LOCK = ROOT / "scripts/brain-lock-windows.txt"
WINDOWS_PY_MINOR = "3.13"


def canonical(name):
    return re.sub("[-_.]+", "-", name.lower())


def parse_lock(text):
    result = {}
    for line in text.replace(chr(92) + "\n", " ").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pin, *hashes = line.split()
        name, version = pin.split("==")
        key = canonical(name)
        if key in result or not hashes or not all(re.fullmatch("--hash=sha256:[a-f0-9]{64}", h) for h in hashes):
            raise SystemExit(f"invalid or duplicate lock entry for {key}")
        result[key] = (version, {h.split(":")[1] for h in hashes})
    return result


def _for_platform(req, platform, minor):
    if ";" not in req:
        return True
    matches = []
    for clause in req.split(";", 1)[1].strip().split(" and "):
        if clause == "sys_platform == 'win32'":
            matches.append(platform == "win32")
        elif m := re.fullmatch(r"python_version (>=|<) '(\d+\.\d+)'", clause):
            version = tuple(map(int, minor.split(".")))
            minimum = tuple(map(int, m[2].split(".")))
            matches.append(version >= minimum if m[1] == ">=" else version < minimum)
        else:
            raise SystemExit(f"unsupported marker {clause}")
    return all(matches)


def check_target_lock(target):
    if target != "windows":
        raise SystemExit("only the Windows lock ships with Flare")
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pins = {}
    for requirement in config["project"]["dependencies"] + config["build-system"]["requires"]:
        if _for_platform(requirement, "win32", WINDOWS_PY_MINOR):
            name, version = requirement.split(";")[0].strip().split("==")
            pins[canonical(name)] = version
    lock = parse_lock(WINDOWS_LOCK.read_text(encoding="utf-8"))
    if pins != {k: v[0] for k, v in lock.items()}:
        raise SystemExit("Windows dependency lock differs from pyproject.toml")
    return pins


def check_report(path):
    lock = parse_lock(WINDOWS_LOCK.read_text(encoding="utf-8"))
    seen = set()
    for item in json.loads(path.read_text(encoding="utf-8"))["install"]:
        meta = item["metadata"]
        key = canonical(meta["name"])
        digest = item["download_info"]["archive_info"]["hashes"]["sha256"]
        if key in seen or key not in lock or meta["version"] != lock[key][0] or digest not in lock[key][1]:
            raise SystemExit(f"unexpected wheel for {key}")
        seen.add(key)
    if seen != set(lock):
        raise SystemExit("missing locked wheels")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check-lock", "check-report"])
    parser.add_argument("--target", required=True, choices=["windows"])
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    check_target_lock(args.target)
    if args.command == "check-report":
        if not args.report:
            parser.error("--report is required")
        check_report(args.report)
