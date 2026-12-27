"""Start bundled local components. Never modify an existing plugin installation."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent
ROOT = Path("/AstrBot")
DATA = ROOT / "data"
PRIVATE = DATA / "astrweave" / "private"
TOKEN = PRIVATE / "wechat-token"


def prepare():
    os.umask(0o077)
    for path in (PRIVATE, Path.home(), DATA / "plugins", DATA / "astrweave" / "wechat"):
        path.mkdir(parents=True, exist_ok=True)
    for source in (BUNDLE / "plugins").iterdir():
        if not source.is_dir() or not source.name.startswith("astrbot_plugin_"):
            continue
        dest = DATA / "plugins" / source.name
        # AstrBot resolves every view relative to the plugin store. Links outside
        # this directory intentionally fail its containment check.
        stamp = PRIVATE / (source.name + ".json")
        if dest.is_symlink() or (dest.exists() and not stamp.is_file()):
            raise RuntimeError(
                f"Unmanaged plugin directory at {dest}. Resolve the collision."
            )
        previous = (
            json.loads(stamp.read_text(encoding="utf-8")) if stamp.exists() else {}
        )
        inventory = {
            str(file.relative_to(source)): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in source.rglob("*")
            if file.is_file() and "__pycache__" not in file.parts
        }
        # Validate before writing. An interrupted update may contain either revision.
        changes = []
        for name in previous.keys() | inventory.keys():
            target = dest / name
            if (
                target.is_symlink()
                or target.resolve() != target
                or not target.is_relative_to(dest)
            ):
                raise RuntimeError(f"Unsafe plugin path at {target}")
            if target.exists():
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
                if digest == inventory.get(name) and name in previous:
                    continue
                if digest != previous.get(name):
                    raise RuntimeError(
                        f"Changed plugin file at {target}. Resolve before upgrading."
                    )
            changes.append((name, target))
        if not changes and inventory == previous:
            continue
        with tempfile.TemporaryDirectory(dir=PRIVATE) as scratch:
            stage = Path(scratch) / "install"
            # Claim only the verified package paths. Replaying either manifest is safe.
            if inventory.keys() - previous.keys():
                stage.write_text(json.dumps(inventory | previous), encoding="utf-8")
                stage.replace(stamp)
            for name, target in changes:
                if name in inventory:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source / name, stage)
                    stage.replace(target)
                else:
                    target.unlink(missing_ok=True)
            stage.write_text(json.dumps(inventory), encoding="utf-8")
            stage.replace(stamp)
    if not TOKEN.exists():
        with TOKEN.open("x", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32))
    if not TOKEN.is_file() or TOKEN.is_symlink() or TOKEN.stat().st_size < 32:
        raise RuntimeError("Invalid local WeChat token file")
    password_file = os.environ.get("ASTRWEAVE_INITIAL_PASSWORD_FILE")
    if password_file:
        os.environ["ASTRBOT_DASHBOARD_INITIAL_PASSWORD"] = (
            Path(password_file).read_text().strip()
        )


def check():
    """Check actual runtime imports, assets and a disconnected Rust process."""
    import importlib
    import importlib.util

    sys.path.insert(0, str(ROOT))
    for name in ("whatsapp_rust", "wechat_native", "antigravity_acp", "astrweave"):
        module = importlib.import_module(f"data.plugins.astrbot_plugin_{name}.main")
        print(name, "loaded", bool(module))
    assert (ROOT / "astrbot/dashboard/dist/index.html").is_file()
    view = DATA / "plugins/astrbot_plugin_astrweave/views/assistant"
    assert (view / "index.html").is_file() and (view / "assistant.js").is_file()
    with tempfile.TemporaryDirectory() as profile:
        calls = "".join(
            json.dumps({"op": op, "id": op}) + "\n"
            for op in ("status", "chats", "stop")
        )
        test = subprocess.run(
            ["astrweave-whatsapp", "--offline", "--headless", "--data-dir", profile],
            input=calls,
            text=True,
            timeout=18,
            capture_output=True,
            check=True,
        )
        rows = {
            r["id"]
            for line in test.stdout.splitlines()
            if (r := json.loads(line)).get("ok")
        }
        if not {"status", "chats", "stop"}.issubset(rows):
            raise RuntimeError("Rust offline check failed")
    for binary in ("wx", "agy", "aw"):
        subprocess.run(
            [binary, "--help"], stdout=subprocess.DEVNULL, timeout=12, check=True
        )
    print("Offline check passed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    prepare()
    if args.check:
        check()
        return
    os.chdir(ROOT)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    children = []
    try:
        if os.getenv("ASTRWEAVE_WECHAT", "1") == "1":
            safe = {
                k: os.environ[k]
                for k in ("HOME", "PATH", "LANG", "TZ", "HTTPS_PROXY", "NO_PROXY")
                if k in os.environ
            }
            children.append(
                subprocess.Popen(
                    [
                        "wx",
                        "serve",
                        "--listen",
                        "127.0.0.1:6174",
                        "--data-dir",
                        str(DATA / "astrweave" / "wechat"),
                        "--token-file",
                        str(TOKEN),
                    ],
                    env=safe,
                )
            )
        children.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "main.py",
                    "--webui-dir",
                    str(ROOT / "astrbot/dashboard/dist"),
                ]
            )
        )
        while not stopping:
            for child in children:
                if child.poll() is not None:
                    raise SystemExit(child.returncode or 1)
            time.sleep(0.5)
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        deadline = time.monotonic() + 35
        for child in reversed(children):
            try:
                child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    main()
