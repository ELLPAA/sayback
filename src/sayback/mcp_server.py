from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from . import __version__
from .daemon import send_daemon_command

MAX_MCP_BYTES = 16 * 1024 * 1024
MAX_MCP_HEADERS = 64
DEFAULT_MCP_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_MCP_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "speak",
        "description": (
            "Read an explanation or answer aloud in the background with natural neural TTS. "
            "Non-blocking: returns immediately while chunk-by-chunk playback continues with "
            "Pause/Resume/Prev/Next/Replay support. Code blocks, diffs, and markdown noise are "
            "automatically stripped while keeping file and function names readable."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "Full text or explanation to read aloud (prose in any language; code blocks are auto-stripped).",
                },
                "spoken_summary": {
                    "type": "string",
                    "description": "Optional custom conversational version to speak instead of sanitizing 'text'.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["replace", "enqueue"],
                    "description": "Default 'replace' interrupts previous speech; 'enqueue' appends to current queue.",
                },
                "voice": {
                    "type": "string",
                    "description": "Optional voice alias (e.g. 'farid', 'dilara', 'andrew', 'aria') or full neural voice ID. Default: auto-detect by language.",
                },
                "rate": {
                    "type": "string",
                    "description": "Optional speech rate such as '+10%', '+0%', '-10%'.",
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "control",
        "description": "Control Sayback voice playback (pause, resume, toggle, stop, next, prev, replay, repeat, status, clear).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["pause", "resume", "toggle", "stop", "next", "prev", "replay", "repeat", "status", "clear"],
                    "description": "Playback control action.",
                }
            },
            "required": ["action"],
        },
    },
]


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _write_jsonrpc(obj: dict[str, Any], framed: bool = False, out_stream: BinaryIO | None = None) -> None:
    target = out_stream if out_stream is not None else sys.stdout.buffer
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if framed:
        target.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    else:
        target.write(raw + b"\n")
    target.flush()


def _read_exact(stream: BinaryIO, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        piece = stream.read(remaining)
        if not piece:
            break
        chunks.append(piece)
        remaining -= len(piece)
    return b"".join(chunks)


def _handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    raw_params = msg.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _jsonrpc_error(req_id, -32602, "Invalid params: expected JSON object")

    if method == "initialize":
        raw_proto = params.get("protocolVersion")
        proto = (
            raw_proto
            if isinstance(raw_proto, str) and raw_proto in SUPPORTED_MCP_PROTOCOL_VERSIONS
            else DEFAULT_MCP_PROTOCOL_VERSION
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "sayback", "version": __version__},
            },
        }

    if method == "notifications/initialized":
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}} if req_id is not None else None

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name")
        raw_args = params.get("arguments")
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return _jsonrpc_error(req_id, -32602, "Invalid params: 'arguments' must be a JSON object")

        if tool_name == "speak":
            resp = send_daemon_command(
                {
                    "cmd": "speak",
                    "text": str(args.get("text") or ""),
                    "spoken_summary": str(args.get("spoken_summary") or ""),
                    "mode": str(args.get("mode") or "replace"),
                    "voice": str(args.get("voice") or ""),
                    "rate": str(args.get("rate") or ""),
                }
            )
        elif tool_name == "control":
            action = str(args.get("action") or "status").strip().lower()
            allowed = {"pause", "resume", "toggle", "stop", "next", "prev", "replay", "repeat", "status", "clear"}
            if action not in allowed:
                return _jsonrpc_error(req_id, -32602, f"Unsupported control action: {action}")
            resp = send_daemon_command({"cmd": action}, auto_spawn=action not in ("status", "clear"))
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}], "isError": True},
            }

        is_err = not bool(resp.get("ok", False))
        summary = (
            f"Sayback {resp.get('status', 'done')}: "
            f"chunk {resp.get('chunk', 0)}/{resp.get('total_chunks', 0)} "
            f"[{resp.get('lang', '-')}/{resp.get('voice', '-')}]"
        )
        if resp.get("note"):
            summary += f" ({resp['note']})"
        if resp.get("last_error"):
            summary += f" [warning: {resp['last_error']}]"
        if resp.get("error"):
            summary = f"Sayback error: {resp['error']}"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": summary}], "isError": is_err},
        }

    if req_id is not None:
        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")
    return None


def run_mcp_stdio(in_stream: BinaryIO | None = None, out_stream: BinaryIO | None = None) -> int:
    stream = in_stream if in_stream is not None else sys.stdin.buffer
    while True:
        first_line = stream.readline(MAX_MCP_BYTES + 1)
        if not first_line:
            break
        if len(first_line) > MAX_MCP_BYTES:
            while not first_line.endswith(b"\n"):
                chunk = stream.readline(65536)
                if not chunk:
                    break
                first_line = chunk
            _write_jsonrpc(_jsonrpc_error(None, -32600, "Message exceeds 16MB limit"), framed=False, out_stream=out_stream)
            continue

        stripped = first_line.strip()
        if not stripped:
            continue

        framed = False
        if stripped.lower().startswith(b"content-length:"):
            framed = True
            raw_len = stripped.split(b":", 1)[1].strip()
            headers_read = 0
            while headers_read < MAX_MCP_HEADERS:
                hdr = stream.readline(8192)
                headers_read += 1
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            try:
                length = int(raw_len)
            except ValueError:
                _write_jsonrpc(_jsonrpc_error(None, -32600, "Invalid Content-Length header"), framed=True, out_stream=out_stream)
                continue
            if length < 0 or length > MAX_MCP_BYTES:
                _write_jsonrpc(_jsonrpc_error(None, -32600, "Content-Length out of allowed bounds (0..16MB)"), framed=True, out_stream=out_stream)
                continue
            payload_bytes = _read_exact(stream, length)
            if len(payload_bytes) < length:
                _write_jsonrpc(_jsonrpc_error(None, -32700, "Unexpected EOF while reading framed message"), framed=True, out_stream=out_stream)
                break
        else:
            payload_bytes = stripped

        try:
            msg = json.loads(payload_bytes.decode("utf-8", errors="replace"))
        except Exception:
            _write_jsonrpc(_jsonrpc_error(None, -32700, "Parse error: invalid JSON"), framed=framed, out_stream=out_stream)
            continue

        if not isinstance(msg, dict):
            _write_jsonrpc(_jsonrpc_error(None, -32600, "Invalid Request: expected JSON object"), framed=framed, out_stream=out_stream)
            continue

        reply = _handle_rpc(msg)
        if reply is not None:
            _write_jsonrpc(reply, framed=framed, out_stream=out_stream)
    return 0
