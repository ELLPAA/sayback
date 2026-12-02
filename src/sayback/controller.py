from __future__ import annotations

import json
import os
import shutil
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

from . import __version__
from .daemon import send_daemon_command, validate_daemon_endpoint
from .paths import get_runtime_dir

RATE_STEPS: tuple[str, ...] = ("-20%", "-10%", "+0%", "+10%", "+20%", "+30%")


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _is_daemon_alive(runtime_dir: Path) -> bool:
    daemon_path = runtime_dir / "daemon.json"
    if not daemon_path.is_file():
        return False
    try:
        info = json.loads(daemon_path.read_text(encoding="utf-8"))
        validate_daemon_endpoint(info)
        pid = int(info.get("pid") or 0)
        return _pid_is_alive(pid)
    except Exception:
        return False


def step_rate(current_rate: str, delta: int) -> str:
    """Step speech rate cleanly across preset percentages."""
    cur = (current_rate or "+10%").strip()
    if cur in RATE_STEPS:
        idx = RATE_STEPS.index(cur)
    else:
        try:
            val = int(cur.replace("%", "").replace("+", ""))
        except ValueError:
            val = 10
        numeric = [int(r.replace("%", "").replace("+", "")) for r in RATE_STEPS]
        idx = min(range(len(numeric)), key=lambda i: abs(numeric[i] - val))
    nxt = max(0, min(len(RATE_STEPS) - 1, idx + delta))
    return RATE_STEPS[nxt]


def map_key_to_action(key: str) -> str | None:
    """Map raw key token (POSIX or Windows) to a controller action."""
    if not key:
        return None
    if key in (" ", "p", "P"):
        return "toggle"
    if key in ("LEFT", "\x1b[D", "\x1bOD", "h", "H", "b", "B"):
        return "prev"
    if key in ("RIGHT", "\x1b[C", "\x1bOC", "l", "L", "n", "N"):
        return "next"
    if key in ("r", "R"):
        return "replay"
    if key in ("c", "C"):
        return "repeat"
    if key in ("s", "S"):
        return "stop"
    if key in ("+", "="):
        return "rate_up"
    if key in ("-", "_"):
        return "rate_down"
    if key in ("q", "Q", "ESC", "\x1b", "\x03"):
        return "quit"
    return None


def read_live_state() -> dict[str, Any]:
    """Read current playback state directly from disk without waking a sleeping daemon."""
    runtime_dir = get_runtime_dir()
    state_path = runtime_dir / "state.json"
    daemon_alive = _is_daemon_alive(runtime_dir)

    base: dict[str, Any] = {
        "status": "idle",
        "daemon_alive": daemon_alive,
        "chunk": 0,
        "total_chunks": 0,
        "lang": "-",
        "voice": "auto",
        "voice_override": "auto",
        "rate": "+10%",
        "current_text": "",
        "last_error": "",
    }
    if not state_path.is_file():
        return base

    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
    except Exception:
        return base

    raw_chunks = raw.get("chunks")
    chunks: list[Any] = raw_chunks if isinstance(raw_chunks, list) else []
    try:
        raw_idx = int(raw.get("chunk_index", 0))
    except (TypeError, ValueError):
        raw_idx = 0
    idx = max(0, min(len(chunks) - 1, raw_idx)) if chunks else 0
    status = str(raw.get("status") or "idle")
    if not daemon_alive and status == "playing":
        status = "paused" if chunks else "idle"

    base.update(
        {
            "status": status,
            "chunk": (idx + 1) if chunks else 0,
            "total_chunks": len(chunks),
            "lang": str(raw.get("lang") or "-"),
            "voice": str(raw.get("voice") or "-"),
            "voice_override": str(raw.get("voice_override") or "auto"),
            "rate": str(raw.get("rate") or "+10%"),
            "current_text": str(chunks[idx]) if chunks else "",
            "last_error": str(raw.get("last_error") or ""),
        }
    )
    return base


def format_controller_frame(state: dict[str, Any], width: int = 76, note: str = "") -> str:
    """Build a clean, fixed-width terminal frame for the live controller."""
    cols = max(44, min(110, width))
    rule = "-" * cols
    status = str(state.get("status") or "idle").upper()
    chunk = int(state.get("chunk") or 0)
    total = int(state.get("total_chunks") or 0)
    lang = str(state.get("lang") or "-")
    voice = str(state.get("voice") or "-")
    rate = str(state.get("rate") or "+10%")
    daemon_tag = "live" if state.get("daemon_alive") else "sleeping"

    bar_w = max(14, min(36, cols - 28))
    filled = int(round((chunk / total) * bar_w)) if total > 0 else 0
    bar = "#" * filled + "." * max(0, bar_w - filled)
    pct = int(round((chunk / total) * 100)) if total > 0 else 0

    raw_text = str(state.get("current_text") or "").strip()
    if not raw_text:
        wrapped_lines = ["(No active message yet. Waiting for AI agent or `sayback say`...)"]
    else:
        wrapped_lines = textwrap.wrap(raw_text, width=cols - 4)[:5]

    lines = [
        f"Sayback Live Controller v{__version__}  [{status}]  (daemon: {daemon_tag})",
        rule,
        f"Progress : [{bar}] {chunk}/{total} ({pct}%)",
        f"Audio    : lang={lang} | voice={voice} | speed={rate}",
        rule,
        "Current chunk:",
        *[f"  {ln}" for ln in wrapped_lines],
        rule,
        "Keys: [Space] Play/Pause  [Left/Right] Prev/Next  [r] Replay  [c] Repeat",
        "      [s] Stop            [+/-] Speed             [q / Esc] Quit",
    ]
    last_err = str(state.get("last_error") or "").strip()
    if last_err:
        lines.append(f"Warning    : {last_err[: cols - 14]}")
    if note:
        lines.append(f"Last action: {note}")
    return "\n".join(lines)


def _poll_key_windows(timeout_s: float) -> str | None:
    import msvcrt

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                ext = msvcrt.getwch()
                return {"K": "LEFT", "M": "RIGHT", "H": "UP", "P": "DOWN"}.get(ext, "")
            if ch == "\x1b":
                return "ESC"
            return ch
        time.sleep(0.025)
    return None


def _poll_key_posix(fd: int, timeout_s: float) -> str | None:
    import select

    rlist, _, _ = select.select([fd], [], [], timeout_s)
    if not rlist:
        return None
    b = os.read(fd, 1)
    if not b:
        return None
    if b == b"\x1b":
        r2, _, _ = select.select([fd], [], [], 0.04)
        if not r2:
            return "ESC"
        seq = b + os.read(fd, 1)
        if seq in (b"\x1b[", b"\x1bO"):
            r3, _, _ = select.select([fd], [], [], 0.04)
            if r3:
                seq += os.read(fd, 1)
        return seq.decode("latin1", errors="ignore")
    return b.decode("utf-8", errors="ignore")


def _execute_action(action: str, state: dict[str, Any]) -> str:
    if action in ("toggle", "prev", "next", "replay", "repeat", "stop"):
        resp = send_daemon_command({"cmd": action}, auto_spawn=True)
        if resp.get("ok"):
            return f"{action} -> {resp.get('status', 'ok')} ({resp.get('chunk', 0)}/{resp.get('total_chunks', 0)})"
        return f"{action} failed: {resp.get('error') or 'unknown error'}"
    if action in ("rate_up", "rate_down"):
        delta = 1 if action == "rate_up" else -1
        new_rate = step_rate(str(state.get("rate") or "+10%"), delta)
        resp = send_daemon_command({"cmd": "set_prefs", "rate": new_rate}, auto_spawn=True)
        return f"speed -> {new_rate}" if resp.get("ok") else f"speed failed: {resp.get('error') or 'error'}"
    return ""


def run_controller(once: bool = False) -> int:
    """Run the interactive keyboard controller in the terminal."""
    is_interactive_tty = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if once or not is_interactive_tty:
        cols = shutil.get_terminal_size(fallback=(76, 24)).columns
        print(format_controller_frame(read_live_state(), width=cols))
        if not once and not is_interactive_tty:
            print("\n(Interactive mode requires a TTY terminal.)", file=sys.stderr)
        return 0

    is_windows = sys.platform == "win32"
    fd = sys.stdin.fileno()
    old_attrs = None
    if not is_windows:
        import termios
        import tty

        old_attrs = termios.tcgetattr(fd)
        tty.setcbreak(fd)

    last_frame = ""
    note = ""
    try:
        sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()
        while True:
            state = read_live_state()
            cols = shutil.get_terminal_size(fallback=(76, 24)).columns
            frame = format_controller_frame(state, width=cols, note=note)
            if frame != last_frame:
                sys.stdout.write("\x1b[H\x1b[2J" + frame + "\n")
                sys.stdout.flush()
                last_frame = frame

            key = _poll_key_windows(0.18) if is_windows else _poll_key_posix(fd, 0.18)
            if not key:
                continue
            action = map_key_to_action(key)
            if action == "quit":
                break
            if action:
                note = _execute_action(action, state)
                last_frame = ""
    except KeyboardInterrupt:
        pass
    finally:
        if not is_windows and old_attrs is not None:
            import termios

            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        sys.stdout.write("\x1b[?25h\n")
        sys.stdout.flush()
    return 0
