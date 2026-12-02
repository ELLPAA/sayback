from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from .paths import ensure_private_dir, replace_with_retry

_PS_SYNTH_SCRIPT = (
    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
    "$text = [Console]::In.ReadToEnd(); "
    "Add-Type -AssemblyName System.Speech; "
    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "try { "
    "$synth.SetOutputToWaveFile($env:SAYBACK_TTS_OUT); "
    "$synth.Speak($text) "
    "} finally { "
    "$synth.Dispose() "
    "}"
)


def _set_private_file_mode(path: Path) -> None:
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def build_system_tts_spec(
    text: str,
    lang: str,
    out_tmp: Path,
    platform_name: str | None = None,
) -> tuple[list[str], bytes, dict[str, str]]:
    """Build safe argv, stdin UTF-8 payload, and env overrides with zero shell/command injection."""
    plat = platform_name or sys.platform
    safe_lang = re.sub(r"[^a-zA-Z0-9_-]", "", lang or "en") or "en"
    stdin_bytes = (text or "").encode("utf-8")
    env = os.environ.copy()

    if plat == "darwin":
        say_bin = shutil.which("say") or "/usr/bin/say"
        if platform_name is None and not os.path.exists(say_bin):
            raise RuntimeError("macOS 'say' binary not found")
        if safe_lang in ("fa", "ar", "zh", "ja", "ko", "hi"):
            raise RuntimeError(
                f"edge-tts unreachable and macOS built-in 'say' lacks default '{safe_lang}' voice"
            )
        return ([say_bin, "-o", str(out_tmp), "-f", "-"], stdin_bytes, env)

    if plat == "win32":
        ps = shutil.which("powershell") or "powershell"
        env["SAYBACK_TTS_OUT"] = str(out_tmp)
        argv = [
            ps,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            _PS_SYNTH_SCRIPT,
        ]
        return (argv, stdin_bytes, env)

    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if platform_name is None and not espeak:
        raise RuntimeError("Neither edge-tts network nor offline espeak-ng available")
    return ([espeak or "espeak-ng", "-v", safe_lang, "-w", str(out_tmp), "--stdin"], stdin_bytes, env)


class AudioCache:
    def __init__(self, cache_dir: Path, max_bytes: int = 25 * 1024 * 1024) -> None:
        self.cache_dir = cache_dir
        self.max_bytes = max_bytes
        ensure_private_dir(self.cache_dir)

    def path_for(self, engine: str, voice: str, rate: str, text: str, ext: str) -> Path:
        digest = hashlib.sha256(f"{engine}|{voice}|{rate}|{text}".encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"chunk_{digest}.{ext.lstrip('.')}"

    def clear(self) -> int:
        removed = 0
        try:
            for p in list(self.cache_dir.iterdir()):
                if p.is_file() and (p.name.startswith("chunk_") or p.name.startswith(".tmp.")):
                    try:
                        p.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        except OSError:
            pass
        return removed

    def prune(self) -> None:
        now = time.time()
        try:
            for tmp in self.cache_dir.glob(".tmp.*"):
                try:
                    if tmp.is_file() and (now - tmp.stat().st_mtime) > 120:
                        tmp.unlink(missing_ok=True)
                except OSError:
                    pass

            files = [p for p in self.cache_dir.glob("chunk_*.*") if p.is_file()]
            total = sum(p.stat().st_size for p in files)
            if total <= self.max_bytes:
                return
            files.sort(key=lambda p: p.stat().st_mtime)
            for p in files:
                if total <= int(self.max_bytes * 0.8):
                    break
                try:
                    sz = p.stat().st_size
                    p.unlink(missing_ok=True)
                    total -= sz
                except OSError:
                    pass
        except OSError:
            pass


@dataclass
class _InflightJob:
    task: asyncio.Task[Path]
    waiters: int = 0


class TTSManager:
    def __init__(self, cache_dir: Path, max_cache_mb: int = 25) -> None:
        self.cache = AudioCache(cache_dir, max_bytes=max_cache_mb * 1024 * 1024)
        self.mode = os.environ.get("SAYBACK_TTS_ENGINE", "auto").strip().lower()
        self.edge_timeout = float(os.environ.get("SAYBACK_EDGE_TIMEOUT", "8.0"))
        self.cooldown_seconds = float(os.environ.get("SAYBACK_EDGE_COOLDOWN", "60.0"))
        self._cb_open_until = 0.0
        self.last_warning = ""
        self._inflight: dict[str, _InflightJob] = {}

    async def _singleflight(self, key: str, factory: Callable[[], Awaitable[Path]]) -> Path:
        job = self._inflight.get(key)
        if job is None or job.task.done():
            task = asyncio.create_task(factory())
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            job = _InflightJob(task=task, waiters=0)
            self._inflight[key] = job
        job.waiters += 1
        try:
            return await asyncio.shield(job.task)
        except asyncio.CancelledError:
            if job.waiters <= 1 and not job.task.done():
                job.task.cancel()
            raise
        finally:
            job.waiters -= 1
            if self._inflight.get(key) is job and (job.task.done() or job.waiters <= 0):
                self._inflight.pop(key, None)

    async def synthesize(self, text: str, voice: str, rate: str = "+10%", lang: str = "en") -> Path:
        ensure_private_dir(self.cache.cache_dir)
        sf_key = f"{self.mode}|{voice}|{rate}|{lang}|{text}"
        return await self._singleflight(
            sf_key,
            lambda: self._synthesize_once(text=text, voice=voice, rate=rate, lang=lang),
        )

    async def _synthesize_once(self, text: str, voice: str, rate: str, lang: str) -> Path:
        if self.mode == "mock":
            target = self.cache.path_for("mock", voice, rate, text, "wav")
            if not target.is_file():
                tmp = target.with_name(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:12]}.{target.name}")
                try:
                    _write_silent_wav(tmp, duration_ms=40)
                    _set_private_file_mode(tmp)
                    replace_with_retry(tmp, target)
                finally:
                    if tmp.exists():
                        tmp.unlink(missing_ok=True)
            self.last_warning = ""
            return target

        if self.mode in ("auto", "edge", "edge-tts"):
            mp3_target = self.cache.path_for("edge", voice, rate, text, "mp3")
            if mp3_target.is_file() and mp3_target.stat().st_size > 128:
                try:
                    mp3_target.touch()
                except OSError:
                    pass
                self.last_warning = ""
                return mp3_target

            now = time.monotonic()
            circuit_open = self.mode == "auto" and now < self._cb_open_until
            last_err: Exception | None = None

            if not circuit_open:
                for attempt in range(2):
                    try:
                        await self._synth_edge(text=text, voice=voice, rate=rate, out_path=mp3_target)
                        self._cb_open_until = 0.0
                        self.last_warning = ""
                        self.cache.prune()
                        return mp3_target
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        last_err = exc
                        if attempt == 0:
                            await asyncio.sleep(0.25)

                if self.mode in ("edge", "edge-tts"):
                    raise RuntimeError(f"edge-tts failed: {last_err}")

                self._cb_open_until = time.monotonic() + self.cooldown_seconds
                self.last_warning = (
                    f"Online neural TTS (edge-tts) unreachable ({last_err}); "
                    f"switched to offline system voice for {int(self.cooldown_seconds)}s."
                )
            else:
                if not self.last_warning:
                    self.last_warning = "Online neural TTS circuit breaker active; using offline system voice."

        sys_ext = "aiff" if sys.platform == "darwin" else "wav"
        sys_target = self.cache.path_for("system", lang, rate, text, sys_ext)
        if sys_target.is_file() and sys_target.stat().st_size > 64:
            return sys_target
        await asyncio.to_thread(self._synth_system, text, lang, sys_target)
        self.cache.prune()
        return sys_target

    async def _synth_edge(self, text: str, voice: str, rate: str, out_path: Path) -> None:
        import edge_tts

        tmp = out_path.with_name(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:12]}.{out_path.name}")
        try:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await asyncio.wait_for(comm.save(str(tmp)), timeout=self.edge_timeout)
            if not tmp.is_file() or tmp.stat().st_size < 128:
                raise RuntimeError("edge-tts produced empty audio")
            _set_private_file_mode(tmp)
            replace_with_retry(tmp, out_path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def _synth_system(self, text: str, lang: str, out_path: Path) -> None:
        tmp = out_path.with_name(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:12]}.{out_path.name}")
        try:
            argv, stdin_bytes, env = build_system_tts_spec(text=text, lang=lang, out_tmp=tmp)
            run_kwargs: dict[str, object] = {
                "input": stdin_bytes,
                "env": env,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.PIPE,
                "timeout": 25,
                "check": False,
            }
            if sys.platform == "win32":
                run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            res = subprocess.run(argv, **run_kwargs)  # type: ignore[arg-type]
            if res.returncode != 0:
                err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-200:]
                raise RuntimeError(
                    f"Offline system TTS ({Path(argv[0]).name}) failed with code {res.returncode}"
                    + (f": {err_txt}" if err_txt else "")
                )
            if not tmp.is_file() or tmp.stat().st_size < 64:
                raise RuntimeError("Offline system TTS produced empty audio output")
            _set_private_file_mode(tmp)
            replace_with_retry(tmp, out_path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)


def _write_silent_wav(path: Path, duration_ms: int = 40) -> None:
    sample_rate = 8000
    n_frames = int(sample_rate * (duration_ms / 1000.0))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
