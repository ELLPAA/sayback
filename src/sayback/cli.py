from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import __version__
from .controller import run_controller
from .daemon import run_daemon_entrypoint, send_daemon_command
from .lang import VOICE_CATALOG, get_voice_catalog_payload
from .mcp_server import run_mcp_stdio
from .paths import get_config_path, get_runtime_dir
from .player import detect_audio_command, select_audio_command
from .tts import AudioCache, TTSManager


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _print_status(resp: dict[str, Any], as_json: bool = False) -> int:
    if as_json:
        print(json.dumps(resp, ensure_ascii=False, indent=2))
        return 0 if resp.get("ok") else 1
    if not resp.get("ok"):
        print(f"sayback: {resp.get('error') or resp.get('note') or 'error'}", file=sys.stderr)
        return 1
    line = (
        f"[{resp.get('status', 'idle')}] "
        f"chunk {resp.get('chunk', 0)}/{resp.get('total_chunks', 0)} | "
        f"lang={resp.get('lang', '-')} | voice={resp.get('voice', '-')}"
    )
    if resp.get("note"):
        line += f" | {resp['note']}"
    print(line)
    if resp.get("last_error"):
        print(f"  warning: {resp['last_error']}", file=sys.stderr)
    if resp.get("current_text"):
        print(f"  text: {resp['current_text']}")
    return 0


def _extract_text_from_transcript(path_str: str) -> str:
    p = Path(path_str).expanduser()
    if not p.is_file():
        return ""
    try:
        raw_lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""

    for line in reversed(raw_lines[-200:]):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not isinstance(entry, dict):
            continue

        raw_msg = entry.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else entry
        role = str(msg.get("role") or entry.get("type") or "").lower()
        if role != "assistant":
            continue

        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = [
                str(block.get("text") or "").strip()
                for block in content
                if isinstance(block, dict) and block.get("type") == "text" and str(block.get("text") or "").strip()
            ]
            if parts:
                return "\n".join(parts)
    return ""


def _cmd_hook() -> int:
    """Claude Code / agent Stop hook handler. Must never fail or block the host agent (always returns 0)."""
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return 0
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"text": raw}

        text = ""
        if isinstance(payload, dict):
            if payload.get("stop_hook_active") is True:
                return 0
            for key in ("last_assistant_message", "assistant_message", "message", "response", "text"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip():
                    text = val.strip()
                    break
            if not text:
                tp = payload.get("transcript_path")
                if isinstance(tp, str) and tp.strip():
                    text = _extract_text_from_transcript(tp.strip())
        if text:
            send_daemon_command({"cmd": "speak", "text": text})
    except Exception:
        pass
    return 0


def _cmd_clear(as_json: bool = False) -> int:
    resp = send_daemon_command({"cmd": "clear"}, auto_spawn=False)
    if resp.get("ok"):
        return _print_status(resp, as_json=as_json)

    runtime_dir = get_runtime_dir()
    state_file = runtime_dir / "state.json"
    try:
        state_file.unlink(missing_ok=True)
    except OSError:
        pass
    removed = AudioCache(runtime_dir / "audio").clear()
    offline_resp = {
        "ok": True,
        "status": "idle",
        "chunk": 0,
        "total_chunks": 0,
        "lang": "-",
        "voice": "-",
        "note": f"cleared disk state and {removed} cached audio files",
    }
    return _print_status(offline_resp, as_json=as_json)


def _cmd_doctor(live: bool = False) -> int:
    audio_mp3 = detect_audio_command()
    audio_wav = select_audio_command(".wav")
    has_edge = bool(importlib.util.find_spec("edge_tts"))
    runtime_dir = get_runtime_dir()
    cfg_path = get_config_path()
    ping = send_daemon_command({"cmd": "ping"}, auto_spawn=False)

    print(f"sayback v{__version__}")
    print(f"  Python       : {sys.version.split()[0]} ({platform.platform()})")
    print(f"  edge-tts     : {'OK' if has_edge else 'MISSING (pip install edge-tts)'}")
    print(f"  Audio (mp3)  : {' '.join(audio_mp3) if audio_mp3 else 'MISSING (install mpv, ffplay, or mpg123)'}")
    print(f"  Audio (wav)  : {' '.join(audio_wav) if audio_wav else 'MISSING'}")
    print(f"  Runtime dir  : {runtime_dir}")
    print(f"  Config path  : {cfg_path} ({'exists' if cfg_path.is_file() else 'default'})")
    print(f"  Daemon state : {'running (pid=' + str(ping.get('pid')) + ')' if ping.get('ok') else 'idle (on-demand)'}")

    live_ok = True
    if live:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = TTSManager(Path(tmp))
            try:
                out_file = asyncio.run(
                    mgr.synthesize("Sayback diagnostic test.", voice="en-US-AndrewNeural", rate="+0%", lang="en")
                )
                size = out_file.stat().st_size if out_file.is_file() else 0
                note = f" (fallback: {mgr.last_warning})" if mgr.last_warning else ""
                print(f"  Live TTS     : OK ({out_file.suffix}, {size} bytes){note}")
            except Exception as exc:
                live_ok = False
                print(f"  Live TTS     : FAILED -> {exc}")
                print("  Tip          : Check internet/proxy access for edge-tts, or install offline TTS (espeak-ng on Linux).")

    return 0 if (audio_mp3 and has_edge and live_ok) else 1


def _read_offline_status() -> dict[str, Any]:
    state_file = get_runtime_dir() / "state.json"
    if not state_file.is_file():
        return {"ok": True, "status": "idle (daemon sleeping)", "chunk": 0, "total_chunks": 0}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state.json root is not an object")
    except Exception:
        return {
            "ok": True,
            "status": "idle (daemon sleeping)",
            "chunk": 0,
            "total_chunks": 0,
            "note": "state.json unreadable; run 'sayback clear' to reset",
        }

    raw_chunks = data.get("chunks")
    chunks: list[Any] = raw_chunks if isinstance(raw_chunks, list) else []
    try:
        raw_idx = int(data.get("chunk_index", 0))
    except (TypeError, ValueError):
        raw_idx = 0
    idx = max(0, min(len(chunks) - 1, raw_idx)) if chunks else 0
    offline_resp: dict[str, Any] = {
        "ok": True,
        "status": f"{data.get('status', 'idle')} (daemon sleeping)",
        "chunk": (idx + 1) if chunks else 0,
        "total_chunks": len(chunks),
        "lang": str(data.get("lang") or "-"),
        "voice": str(data.get("voice") or "-"),
        "current_text": str(chunks[idx])[:140] if chunks else "",
    }
    if data.get("last_error"):
        offline_resp["last_error"] = str(data.get("last_error"))
    return offline_resp


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        prog="sayback",
        description="Sayback: Accessible, code-aware voice reader (MCP Server + CLI Controller).",
    )
    parser.add_argument("--version", action="version", version=f"sayback {__version__}")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")

    sub = parser.add_subparsers(dest="subcmd")

    sub.add_parser("mcp", help="Start MCP stdio server for AI coding agents")

    p_say = sub.add_parser("say", help="Speak text aloud (reads stdin if no text argument is given; use -- before text starting with -)")
    p_say.add_argument("text", nargs="*", help="Text to speak")
    p_say.add_argument("--enqueue", action="store_true", help="Append to current playback queue")
    p_say.add_argument("--voice", default="", help="Voice alias (e.g. andrew, farid) or neural ID")
    p_say.add_argument("--rate", default="", help="Speech rate (e.g. +10%%, +0%%, -10%%)")

    p_prefs = sub.add_parser("prefs", help="Save default playback speed or voice preference")
    p_prefs.add_argument("--rate", default="", help="Default speech rate (e.g. -10%%, +0%%, +10%%, +25%%)")
    p_prefs.add_argument("--voice", default=None, help="Default voice ('auto', alias, or neural voice ID)")

    p_ctrl = sub.add_parser(
        "controller",
        aliases=["ui"],
        help="Open live keyboard controller in the terminal (Space, Left/Right, r, s, +/-, q)",
    )
    p_ctrl.add_argument("--once", action="store_true", help="Render one status frame and exit")

    for action, help_txt in (
        ("toggle", "Toggle pause / resume"),
        ("pause", "Pause current playback and save chunk position"),
        ("resume", "Resume playback from saved chunk position"),
        ("stop", "Stop playback completely"),
        ("next", "Skip to next sentence/chunk"),
        ("prev", "Go back to previous sentence/chunk"),
        ("replay", "Replay entire last message from chunk 1"),
        ("repeat", "Repeat only the current chunk"),
        ("status", "Show current playback status and chunk index"),
        ("clear", "Delete saved playback state and cached audio files"),
        ("shutdown", "Stop background daemon immediately"),
    ):
        sub.add_parser(action, help=help_txt)

    p_voices = sub.add_parser("voices", help="List built-in multi-language neural voices")
    p_voices.add_argument("--json", dest="voices_json", action="store_true", help="Output voice catalog as JSON")
    sub.add_parser("hook", help="Read agent Stop-hook JSON from stdin and speak response")
    p_doc = sub.add_parser("doctor", help="Check audio player, TTS engine, and runtime health")
    p_doc.add_argument("--live", action="store_true", help="Run a short live TTS synthesis check")
    sub.add_parser("_daemon", help=argparse.SUPPRESS)

    args = parser.parse_args(argv)
    cmd = args.subcmd or "status"

    if cmd == "_daemon":
        return run_daemon_entrypoint()
    if cmd == "mcp":
        return run_mcp_stdio()
    if cmd == "doctor":
        return _cmd_doctor(live=bool(getattr(args, "live", False)))
    if cmd == "hook":
        return _cmd_hook()
    if cmd == "clear":
        return _cmd_clear(as_json=args.json)
    if cmd in ("controller", "ui"):
        return run_controller(once=bool(getattr(args, "once", False)))
    if cmd == "voices":
        if args.json or getattr(args, "voices_json", False):
            print(json.dumps(get_voice_catalog_payload(), ensure_ascii=False, indent=2))
            return 0
        for lang, presets in VOICE_CATALOG.items():
            print(f"  {lang:4s} -> default: {presets['default']:24s} | female: {presets['female']}")
        return 0
    if cmd == "prefs":
        req: dict[str, Any] = {"cmd": "set_prefs"}
        if args.rate:
            req["rate"] = args.rate
        if args.voice is not None:
            req["voice"] = args.voice
        resp = send_daemon_command(req, auto_spawn=True)
        return _print_status(resp, as_json=args.json)
    if cmd == "say":
        joined = " ".join(args.text).strip()
        if not joined and not sys.stdin.isatty():
            joined = sys.stdin.read().strip()
        if not joined:
            print("sayback say: provide text argument or pipe stdin", file=sys.stderr)
            return 1
        resp = send_daemon_command(
            {
                "cmd": "speak",
                "text": joined,
                "mode": "enqueue" if args.enqueue else "replace",
                "voice": args.voice,
                "rate": args.rate,
            }
        )
        return _print_status(resp, as_json=args.json)

    resp = send_daemon_command(
        {"cmd": cmd},
        auto_spawn=cmd not in ("status", "shutdown"),
    )
    if cmd == "status" and not resp.get("ok"):
        return _print_status(_read_offline_status(), as_json=args.json)

    return _print_status(resp, as_json=args.json)


if __name__ == "__main__":
    raise SystemExit(main())
