from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
import warnings
from pathlib import Path
from typing import Any

from . import __version__
from .chunker import chunk_text
from .lang import detect_anchor_language, resolve_voice
from .paths import atomic_write_json, ensure_private_dir, get_config_path, get_runtime_dir, load_config
from .player import AudioPlayer
from .sanitizer import sanitize_for_speech
from .tts import TTSManager

STATE_SCHEMA_VERSION = 2
SOCKET_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_IDLE_SECONDS = int(os.environ.get("SAYBACK_IDLE_TIMEOUT", "300"))
_HTTP_VERBS = (b"GET ", b"POST ", b"PUT ", b"DELETE ", b"HEAD ", b"OPTIONS ", b"CONNECT ")
_SPAWNED_PROCS: list[subprocess.Popen[Any]] = []


def validate_daemon_endpoint(info: Any) -> tuple[str, int, str]:
    """Strictly validate daemon.json endpoint; reject non-loopback hosts and invalid ports/tokens."""
    if not isinstance(info, dict):
        raise ValueError("daemon.json payload must be a JSON object")
    host = str(info.get("host") or "").strip()
    if host != "127.0.0.1":
        raise ValueError(f"Refusing non-loopback daemon host: {host!r}")
    raw_port = info.get("port")
    if isinstance(raw_port, bool) or not isinstance(raw_port, (int, str)):
        raise ValueError("Invalid daemon port")
    port = int(raw_port)
    if port < 1 or port > 65535:
        raise ValueError(f"Daemon port out of range: {port}")
    token = str(info.get("token") or "").strip()
    if len(token) < 16:
        raise ValueError("Invalid daemon auth token")
    return host, port, token


class _FileLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh: Any = None

    def acquire_nonblocking(self) -> bool:
        ensure_private_dir(self.path.parent)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        fd = os.open(str(self.path), flags, 0o600)
        self._fh = os.fdopen(fd, "r+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                self._fh.seek(0, os.SEEK_END)
                if self._fh.tell() == 0:
                    self._fh.write(b"0")
                    self._fh.flush()
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.release()
            return False

    def release(self) -> None:
        if self._fh is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    try:
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                self._fh.close()
            except Exception:
                pass
            self._fh = None


class SaybackDaemon:
    def __init__(self) -> None:
        self.runtime_dir = get_runtime_dir()
        self.state_path = self.runtime_dir / "state.json"
        self.daemon_info_path = self.runtime_dir / "daemon.json"
        self.lock_path = self.runtime_dir / "daemon.lock"
        self.log_path = self.runtime_dir / "daemon.log"

        self.token = secrets.token_hex(24)
        self.tts = TTSManager(self.runtime_dir / "audio", max_cache_mb=25)
        self.player = AudioPlayer()
        self._prefetch_sem = asyncio.Semaphore(2)
        self._prefetch_tasks: set[asyncio.Task[None]] = set()
        self._cmd_lock = asyncio.Lock()
        self._recent_reqs: dict[str, tuple[float, dict[str, Any]]] = {}

        cfg = load_config()
        self.status = "idle"
        self.message_id = ""
        self.chunks: list[str] = []
        self.chunk_meta: list[dict[str, str]] = []
        self.chunk_index = 0
        self.lang = "en"
        self.voice = "en-US-AndrewNeural"
        self.rate = str(cfg.get("rate") or os.environ.get("SAYBACK_RATE", "+10%"))
        self.voice_override = str(cfg.get("voice_override") or "auto")
        self.last_error = ""

        self._run_seq = 0
        self._play_task: asyncio.Task[None] | None = None
        self._last_activity = time.monotonic()
        self._shutdown_event = asyncio.Event()
        self._load_state()

    def _log(self, msg: str) -> None:
        try:
            ensure_private_dir(self.log_path.parent)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
            fd = os.open(str(self.log_path), flags, 0o600)
            with os.fdopen(fd, "ab") as fh:
                line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n".encode("utf-8", errors="replace")
                fh.write(line)
        except Exception:
            pass

    def _sync_active_meta(self) -> None:
        if self.chunks and 0 <= self.chunk_index < len(self.chunk_meta):
            meta = self.chunk_meta[self.chunk_index]
            self.lang = str(meta.get("lang") or self.lang)
            self.voice = str(meta.get("voice") or self.voice)
            self.rate = str(meta.get("rate") or self.rate)
            self.message_id = str(meta.get("message_id") or self.message_id)

    def _load_state(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            raw_status = str(data.get("status", "idle"))
            self.chunks = [str(c) for c in (data.get("chunks") or []) if str(c).strip()]
            self.chunk_index = int(data.get("chunk_index", 0))
            if self.chunks:
                self.chunk_index = max(0, min(len(self.chunks) - 1, self.chunk_index))
            else:
                self.chunk_index = 0

            if raw_status == "playing" and self.chunks:
                self.status = "paused"
            elif raw_status in ("paused", "stopped", "idle"):
                self.status = raw_status
            else:
                self.status = "idle"

            self.message_id = str(data.get("message_id", ""))
            self.lang = str(data.get("lang", "en"))
            self.voice = str(data.get("voice", "en-US-AndrewNeural"))
            self.rate = str(data.get("rate", self.rate))
            self.voice_override = str(data.get("voice_override", self.voice_override))
            self.last_error = str(data.get("last_error", ""))

            raw_meta = data.get("chunk_meta")
            if isinstance(raw_meta, list) and len(raw_meta) == len(self.chunks):
                self.chunk_meta = [
                    {
                        "lang": str(m.get("lang") or self.lang),
                        "voice": str(m.get("voice") or self.voice),
                        "rate": str(m.get("rate") or self.rate),
                        "message_id": str(m.get("message_id") or self.message_id),
                    }
                    if isinstance(m, dict)
                    else {
                        "lang": self.lang,
                        "voice": self.voice,
                        "rate": self.rate,
                        "message_id": self.message_id,
                    }
                    for m in raw_meta
                ]
            else:
                self.chunk_meta = [
                    {
                        "lang": self.lang,
                        "voice": self.voice,
                        "rate": self.rate,
                        "message_id": self.message_id,
                    }
                    for _ in self.chunks
                ]
            self._sync_active_meta()
        except Exception as exc:
            self._log(f"state load warning: {exc}")

    def _save_state(self) -> None:
        self._sync_active_meta()
        payload = {
            "schema_version": STATE_SCHEMA_VERSION,
            "updated_at": time.time(),
            "status": self.status,
            "message_id": self.message_id,
            "chunk_index": self.chunk_index,
            "total_chunks": len(self.chunks),
            "lang": self.lang,
            "voice": self.voice,
            "voice_override": self.voice_override,
            "rate": self.rate,
            "chunks": self.chunks,
            "chunk_meta": self.chunk_meta,
            "last_error": self.last_error,
        }
        try:
            atomic_write_json(self.state_path, payload, private=True)
        except Exception as exc:
            self._log(f"state save error: {exc}")

    def _status_payload(self, note: str = "") -> dict[str, Any]:
        self._sync_active_meta()
        cur_text = ""
        if self.chunks and 0 <= self.chunk_index < len(self.chunks):
            cur_text = self.chunks[self.chunk_index]
        res: dict[str, Any] = {
            "ok": True,
            "version": __version__,
            "status": self.status,
            "message_id": self.message_id,
            "chunk": (self.chunk_index + 1) if self.chunks else 0,
            "total_chunks": len(self.chunks),
            "lang": self.lang,
            "voice": self.voice,
            "voice_override": self.voice_override,
            "rate": self.rate,
            "current_text": cur_text[:220],
        }
        if self.last_error:
            res["last_error"] = self.last_error
        if note:
            res["note"] = note
        return res

    async def _cancel_prefetch_tasks(self) -> None:
        if not self._prefetch_tasks:
            return
        tasks = list(self._prefetch_tasks)
        self._prefetch_tasks.clear()
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _cancel_playback(self, cancel_prefetch: bool = True) -> None:
        self._run_seq += 1
        await self.player.stop()
        task = self._play_task
        self._play_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if cancel_prefetch:
            await self._cancel_prefetch_tasks()

    def _start_playback(self) -> None:
        self._run_seq += 1
        run_id = self._run_seq
        self._play_task = asyncio.create_task(self._playback_loop(run_id))

    def _spawn_prefetch(
        self,
        idx: int,
        chunks_snap: list[str],
        meta_snap: list[dict[str, str]],
    ) -> None:
        if idx < 0 or idx >= len(chunks_snap) or idx >= len(meta_snap):
            return
        meta = meta_snap[idx]
        t = asyncio.create_task(
            self._prefetch_chunk(
                text=chunks_snap[idx],
                voice=meta["voice"],
                rate=meta["rate"],
                lang=meta["lang"],
                idx=idx,
            )
        )
        self._prefetch_tasks.add(t)
        t.add_done_callback(self._prefetch_tasks.discard)

    async def _prefetch_chunk(self, text: str, voice: str, rate: str, lang: str, idx: int) -> None:
        async with self._prefetch_sem:
            try:
                await self.tts.synthesize(text, voice=voice, rate=rate, lang=lang)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log(f"prefetch chunk {idx} warning: {exc}")

    async def _playback_loop(self, run_id: int) -> None:
        try:
            while self._run_seq == run_id and self.status == "playing" and self.chunk_index < len(self.chunks):
                self._last_activity = time.monotonic()
                self._sync_active_meta()
                idx = self.chunk_index
                text = self.chunks[idx]
                voice = self.voice
                rate = self.rate
                lang = self.lang
                snap_chunks = list(self.chunks)
                snap_meta = list(self.chunk_meta)
                self._save_state()

                for ahead in (idx + 1, idx + 2):
                    if ahead < len(snap_chunks):
                        self._spawn_prefetch(ahead, snap_chunks, snap_meta)

                audio_path = await self.tts.synthesize(text, voice=voice, rate=rate, lang=lang)
                if self._run_seq != run_id or self.status != "playing":
                    return

                prev_err = self.last_error
                self.last_error = self.tts.last_warning
                if self.last_error != prev_err:
                    self._save_state()

                await self.player.play_and_wait(audio_path)
                if self._run_seq != run_id or self.status != "playing":
                    return

                self._last_activity = time.monotonic()
                self.chunk_index += 1

            if self._run_seq == run_id and self.status == "playing":
                self.status = "idle"
                self.chunk_index = 0
                self._sync_active_meta()
                self._save_state()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            self._log(f"playback error: {exc}")
            if self._run_seq == run_id:
                self.status = "paused"
                self._save_state()

    def _check_idempotency(self, req_id: str) -> dict[str, Any] | None:
        if not req_id:
            return None
        now = time.monotonic()
        expired = [k for k, (ts, _) in self._recent_reqs.items() if now - ts > 30.0]
        for k in expired:
            self._recent_reqs.pop(k, None)
        hit = self._recent_reqs.get(req_id)
        return dict(hit[1]) if hit is not None else None

    def _store_idempotency(self, req_id: str, resp: dict[str, Any]) -> None:
        if not req_id:
            return
        if len(self._recent_reqs) >= 128:
            oldest_key = min(self._recent_reqs, key=lambda k: self._recent_reqs[k][0])
            self._recent_reqs.pop(oldest_key, None)
        self._recent_reqs[req_id] = (time.monotonic(), dict(resp))

    async def handle_command(self, req: dict[str, Any]) -> dict[str, Any]:
        self._last_activity = time.monotonic()
        cmd = str(req.get("cmd", "")).strip().lower()

        if cmd == "ping":
            return {"ok": True, "version": __version__, "pid": os.getpid(), "status": self.status}

        if cmd == "status":
            return self._status_payload()

        req_id = str(req.get("req_id") or "").strip()[:64]
        async with self._cmd_lock:
            cached = self._check_idempotency(req_id)
            if cached is not None:
                return cached
            resp = await self._handle_locked(cmd, req)
            self._store_idempotency(req_id, resp)
            return resp

    async def _handle_locked(self, cmd: str, req: dict[str, Any]) -> dict[str, Any]:
        if cmd == "shutdown":
            await self._cancel_playback(cancel_prefetch=True)
            if self.status == "playing":
                self.status = "paused"
            self._save_state()
            self._shutdown_event.set()
            return {"ok": True, "note": "shutting down"}

        if cmd == "clear":
            await self._cancel_playback(cancel_prefetch=True)
            self.status = "idle"
            self.message_id = ""
            self.chunks = []
            self.chunk_meta = []
            self.chunk_index = 0
            self.last_error = ""
            try:
                self.state_path.unlink(missing_ok=True)
            except OSError:
                pass
            removed = self.tts.cache.clear()
            return self._status_payload(note=f"cleared state and {removed} cached audio files")

        if cmd == "set_prefs":
            cfg = load_config()
            was_playing = self.status == "playing"
            await self._cancel_playback(cancel_prefetch=True)

            new_rate = str(req.get("rate") or "").strip()
            if new_rate:
                self.rate = new_rate
                cfg["rate"] = new_rate
                for meta in self.chunk_meta:
                    meta["rate"] = new_rate

            if "voice" in req and req.get("voice") is not None:
                v_req = str(req.get("voice") or "").strip() or "auto"
                self.voice_override = v_req
                cfg["voice_override"] = v_req
                cfg_voices = cfg.get("voices") if isinstance(cfg.get("voices"), dict) else None
                self.voice = resolve_voice(
                    lang=self.lang,
                    requested_voice="" if v_req == "auto" else v_req,
                    config_voices=cfg_voices,
                )
                for meta in self.chunk_meta:
                    meta["voice"] = resolve_voice(
                        lang=str(meta.get("lang") or self.lang),
                        requested_voice="" if v_req == "auto" else v_req,
                        config_voices=cfg_voices,
                    )

            atomic_write_json(get_config_path(), cfg, private=True)
            if was_playing and self.chunks:
                self.status = "playing"
                self._save_state()
                self._start_playback()
            else:
                self._save_state()
            return self._status_payload(note="preferences updated")

        if cmd == "speak":
            cfg = load_config()
            raw_summary = str(req.get("spoken_summary") or "").strip()
            raw_text = raw_summary if raw_summary else str(req.get("text") or "")
            cleaned = sanitize_for_speech(raw_text, pronunciations=cfg.get("pronunciations"))
            new_chunks = chunk_text(cleaned)
            if not new_chunks:
                return self._status_payload(note="empty text after code/markdown sanitization")

            default_lang = str(cfg.get("default_lang") or os.environ.get("SAYBACK_DEFAULT_LANG", "en"))
            lang = detect_anchor_language(cleaned, default_lang=default_lang)
            override = str(req.get("voice") or "").strip()
            if not override:
                saved_ov = str(cfg.get("voice_override") or self.voice_override or "auto").strip()
                if saved_ov and saved_ov.lower() != "auto":
                    override = saved_ov
            self.voice_override = str(cfg.get("voice_override") or "auto")
            voice = resolve_voice(
                lang=lang,
                requested_voice=override,
                config_voices=cfg.get("voices") if isinstance(cfg.get("voices"), dict) else None,
            )
            rate = str(req.get("rate") or cfg.get("rate") or os.environ.get("SAYBACK_RATE", "+10%")).strip()
            mode = str(req.get("mode") or "replace").strip().lower()
            msg_id = uuid.uuid4().hex[:10]
            new_meta = [
                {"lang": lang, "voice": voice, "rate": rate, "message_id": msg_id}
                for _ in new_chunks
            ]

            if mode == "enqueue" and self.chunks and self.status in ("playing", "paused"):
                if len(self.chunk_meta) != len(self.chunks):
                    self.chunk_meta = [
                        {"lang": self.lang, "voice": self.voice, "rate": self.rate, "message_id": self.message_id}
                        for _ in self.chunks
                    ]
                self.chunks.extend(new_chunks)
                self.chunk_meta.extend(new_meta)
                self._save_state()
                return self._status_payload(note=f"enqueued {len(new_chunks)} chunks")

            await self._cancel_playback(cancel_prefetch=True)
            self.message_id = msg_id
            self.chunks = new_chunks
            self.chunk_meta = new_meta
            self.chunk_index = 0
            self.lang = lang
            self.voice = voice
            self.rate = rate
            self.last_error = ""
            self.status = "playing"
            self._save_state()
            self._start_playback()
            return self._status_payload(note=f"queued {len(new_chunks)} chunks")

        if cmd == "pause":
            if self.status == "playing":
                self.status = "paused"
                await self._cancel_playback(cancel_prefetch=True)
                self._save_state()
                return self._status_payload(note="paused")
            return self._status_payload(note=f"already {self.status}")

        if cmd == "resume":
            if self.status == "playing":
                return self._status_payload(note="already playing")
            if not self.chunks:
                return self._status_payload(note="no message in state to resume")
            if self.chunk_index >= len(self.chunks):
                self.chunk_index = 0
            self._sync_active_meta()
            self.status = "playing"
            self._save_state()
            self._start_playback()
            return self._status_payload(note="resumed")

        if cmd == "toggle":
            if self.status == "playing":
                return await self._handle_locked("pause", req)
            if self.chunks:
                return await self._handle_locked("resume", req)
            return self._status_payload(note="no message loaded yet")

        if cmd == "stop":
            await self._cancel_playback(cancel_prefetch=True)
            self.status = "stopped"
            self.chunk_index = 0
            self._sync_active_meta()
            self._save_state()
            return self._status_payload(note="stopped")

        if cmd == "next":
            if not self.chunks:
                return self._status_payload(note="no message loaded")
            await self._cancel_playback(cancel_prefetch=False)
            if self.chunk_index + 1 < len(self.chunks):
                self.chunk_index += 1
                self._sync_active_meta()
                self.status = "playing"
                self._save_state()
                self._start_playback()
                return self._status_payload(note="skipped to next chunk")
            await self._cancel_prefetch_tasks()
            self.status = "idle"
            self.chunk_index = 0
            self._sync_active_meta()
            self._save_state()
            return self._status_payload(note="reached end of message")

        if cmd == "prev":
            if not self.chunks:
                return self._status_payload(note="no message loaded")
            await self._cancel_playback(cancel_prefetch=False)
            self.chunk_index = max(0, self.chunk_index - 1)
            self._sync_active_meta()
            self.status = "playing"
            self._save_state()
            self._start_playback()
            return self._status_payload(note="moved to previous chunk")

        if cmd == "replay":
            if not self.chunks:
                return self._status_payload(note="no message in history to replay")
            await self._cancel_playback(cancel_prefetch=False)
            self.chunk_index = 0
            self._sync_active_meta()
            self.status = "playing"
            self._save_state()
            self._start_playback()
            return self._status_payload(note="replaying message from chunk 1")

        if cmd in ("repeat", "replay_chunk"):
            if not self.chunks:
                return self._status_payload(note="no message loaded")
            await self._cancel_playback(cancel_prefetch=False)
            self._sync_active_meta()
            self.status = "playing"
            self._save_state()
            self._start_playback()
            return self._status_payload(note="repeating current chunk")

        return {"ok": False, "error": f"Unknown command: {cmd}"}

    async def _client_handler(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=8.0)
            if not raw:
                return
            if raw.lstrip()[:8].upper().startswith(_HTTP_VERBS):
                return
            try:
                req = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                self._log(f"client handler invalid JSON ({exc.msg} at pos {exc.pos})")
                writer.write(b'{"ok": false, "error": "invalid request"}\n')
                await writer.drain()
                return
            req_token = req.get("token") if isinstance(req, dict) else None
            token_ok = isinstance(req_token, str) and secrets.compare_digest(
                req_token.encode("utf-8", errors="surrogatepass"),
                self.token.encode("utf-8"),
            )
            if not isinstance(req, dict) or not token_ok:
                resp: dict[str, Any] = {"ok": False, "error": "unauthorized"}
            else:
                resp = await self.handle_command(req)
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            self._log(f"client handler error ({type(exc).__name__}): {exc}")
            try:
                err_resp = {"ok": False, "error": "internal server error"}
                writer.write((json.dumps(err_resp) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _idle_watchdog(self) -> None:
        while not self._shutdown_event.is_set():
            await asyncio.sleep(2.0)
            if self.status == "playing":
                self._last_activity = time.monotonic()
                continue
            if time.monotonic() - self._last_activity >= DEFAULT_IDLE_SECONDS:
                self._log("idle timeout reached; exiting cleanly")
                if self.chunks or self.state_path.is_file():
                    self._save_state()
                self._shutdown_event.set()
                break

    async def serve(self) -> int:
        lock = _FileLock(self.lock_path)
        if not lock.acquire_nonblocking():
            return 0

        server: asyncio.AbstractServer | None = None
        watchdog: asyncio.Task[None] | None = None
        try:
            server = await asyncio.start_server(
                self._client_handler,
                host="127.0.0.1",
                port=0,
                limit=SOCKET_MAX_BYTES,
            )
            sock = server.sockets[0]
            port = int(sock.getsockname()[1])
            atomic_write_json(
                self.daemon_info_path,
                {
                    "host": "127.0.0.1",
                    "port": port,
                    "token": self.token,
                    "pid": os.getpid(),
                    "version": __version__,
                    "started_at": time.time(),
                },
                private=True,
            )
            self._log(f"daemon started on 127.0.0.1:{port} (pid={os.getpid()})")
            watchdog = asyncio.create_task(self._idle_watchdog())
            await self._shutdown_event.wait()
            return 0
        finally:
            if watchdog is not None:
                watchdog.cancel()
                await asyncio.gather(watchdog, return_exceptions=True)
            await self._cancel_playback(cancel_prefetch=True)
            if server is not None:
                server.close()
                await server.wait_closed()
            try:
                if self.daemon_info_path.is_file():
                    info = json.loads(self.daemon_info_path.read_text(encoding="utf-8"))
                    if isinstance(info, dict) and info.get("pid") == os.getpid():
                        self.daemon_info_path.unlink(missing_ok=True)
            except Exception:
                pass
            lock.release()


def _reap_spawned(wait_all: bool = False) -> None:
    alive: list[subprocess.Popen[Any]] = []
    for proc in _SPAWNED_PROCS:
        if wait_all:
            try:
                proc.wait(timeout=1.5)
            except Exception:
                pass
        if proc.poll() is None:
            alive.append(proc)
    _SPAWNED_PROCS[:] = alive


def _raw_rpc(payload: dict[str, Any], timeout: float = 2.0) -> dict[str, Any] | None:
    import socket

    info_path = get_runtime_dir() / "daemon.json"
    if not info_path.is_file():
        return None
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        host, port, token = validate_daemon_endpoint(info)
    except Exception:
        return None

    req = dict(payload)
    req["token"] = token
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = sock.recv(8192)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > SOCKET_MAX_BYTES:
                    return None
                if b"\n" in chunk:
                    break
            buf = b"".join(chunks)
        line = buf.split(b"\n", 1)[0]
        if not line:
            return None
        parsed = json.loads(line.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _spawn_background_daemon() -> None:
    _reap_spawned(wait_all=False)
    get_runtime_dir()
    pkg_root = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    cur_pp = env.get("PYTHONPATH", "")
    if pkg_root not in cur_pp.split(os.pathsep):
        env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{cur_pp}" if cur_pp else pkg_root

    py_exe = sys.executable
    if sys.platform == "win32":
        pyw = Path(sys.executable).with_name("pythonw.exe")
        if pyw.is_file():
            py_exe = str(pyw)

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
    }
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True

    warnings.filterwarnings("ignore", category=ResourceWarning, module="subprocess")
    proc = subprocess.Popen(
        [py_exe, "-m", "sayback.cli", "_daemon"],
        **kwargs,
    )
    _SPAWNED_PROCS.append(proc)


def _spawn_and_wait_ready(timeout_s: float = 4.0) -> bool:
    _spawn_background_daemon()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(0.06)
        ping = _raw_rpc({"cmd": "ping"}, timeout=0.6)
        if ping and ping.get("ok"):
            return True
    return False


def send_daemon_command(payload: dict[str, Any], auto_spawn: bool = True) -> dict[str, Any]:
    req_payload = dict(payload)
    cmd = str(req_payload.get("cmd") or "").strip().lower()
    if cmd not in ("ping", "status") and "req_id" not in req_payload:
        req_payload["req_id"] = uuid.uuid4().hex[:16]

    ping = _raw_rpc({"cmd": "ping"}, timeout=0.8)
    if (
        ping
        and ping.get("ok")
        and ping.get("version") != __version__
        and ping.get("status") != "playing"
        and cmd != "shutdown"
    ):
        _raw_rpc({"cmd": "shutdown"}, timeout=1.0)
        _reap_spawned(wait_all=True)
        ping = None

    if not (ping and ping.get("ok")):
        if not auto_spawn:
            return {"ok": False, "status": "offline", "note": "daemon is not running"}
        if not _spawn_and_wait_ready(4.0):
            return {"ok": False, "error": "Timed out waiting for sayback background daemon to start"}

    resp = _raw_rpc(req_payload, timeout=5.0)
    if resp is None and auto_spawn and cmd not in ("shutdown", "ping"):
        # Retry once if the daemon exited due to idle timeout right between ping and request
        if _spawn_and_wait_ready(4.0):
            resp = _raw_rpc(req_payload, timeout=5.0)

    if cmd == "shutdown":
        _reap_spawned(wait_all=True)
    if resp is None:
        return {"ok": False, "error": "Failed to communicate with sayback daemon"}
    return resp


def run_daemon_entrypoint() -> int:
    daemon = SaybackDaemon()
    try:
        return asyncio.run(daemon.serve())
    except Exception as exc:
        daemon._log(f"fatal daemon crash: {exc!r}")
        raise
