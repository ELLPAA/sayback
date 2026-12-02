from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any


def ensure_private_dir(path: Path) -> Path:
    """Create directory and enforce 0700 permissions on POSIX."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def replace_with_retry(src: Path, dst: Path, retries: int = 5) -> None:
    """Atomically replace dst with src, retrying transient Windows file-lock errors."""
    last_err: OSError | None = None
    for attempt in range(max(1, retries)):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_err = exc
            if sys.platform != "win32" or attempt == retries - 1:
                raise
            time.sleep(0.02 * (attempt + 1))
        except OSError as exc:
            last_err = exc
            if sys.platform != "win32" or attempt == retries - 1:
                raise
            time.sleep(0.02 * (attempt + 1))
    if last_err is not None:
        raise last_err


def get_runtime_dir() -> Path:
    override = os.environ.get("SAYBACK_HOME", "").strip()
    if override:
        base = Path(override).expanduser()
    elif sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local_app) / "sayback"
    else:
        xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
        base = (Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")) / "sayback"
    return ensure_private_dir(base)


def get_config_path() -> Path:
    override = os.environ.get("SAYBACK_HOME", "").strip()
    if override:
        cfg_dir = Path(override).expanduser()
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        cfg_dir = Path(appdata) / "sayback"
    else:
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        cfg_dir = (Path(xdg_cfg) if xdg_cfg else (Path.home() / ".config")) / "sayback"
    ensure_private_dir(cfg_dir)
    return cfg_dir / "config.json"


def load_config() -> dict[str, Any]:
    path = get_config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def atomic_write_json(path: Path, payload: dict[str, Any], private: bool = True) -> None:
    ensure_private_dir(path.parent)
    tmp = path.with_name(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:12]}.{path.name}")
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    mode = 0o600 if private else 0o644
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(str(tmp), flags, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if private and sys.platform != "win32":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        replace_with_retry(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
