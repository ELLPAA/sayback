from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path


def select_audio_command(ext: str = ".mp3") -> list[str] | None:
    """Select an OS audio player compatible with the given file extension."""
    backend = os.environ.get("SAYBACK_AUDIO_BACKEND", "auto").strip().lower()
    if backend == "null":
        return ["null"]
    if sys.platform == "darwin":
        afplay = shutil.which("afplay") or "/usr/bin/afplay"
        return [afplay] if os.path.exists(afplay) else None
    if sys.platform == "win32":
        return ["winmm"]

    norm_ext = (ext or ".mp3").lower()
    if not norm_ext.startswith("."):
        norm_ext = "." + norm_ext

    candidates: list[list[str]] = [
        ["mpv", "--no-video", "--really-quiet"],
        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error"],
        ["cvlc", "--play-and-exit", "--quiet"],
        ["play", "-q"],
    ]
    if norm_ext == ".mp3":
        candidates.insert(2, ["mpg123", "-q"])
    elif norm_ext in (".wav", ".aiff", ".aif"):
        candidates.extend([["paplay"], ["pw-play"], ["aplay", "-q"]])

    for candidate in candidates:
        if shutil.which(candidate[0]):
            return candidate
    return None


def detect_audio_command() -> list[str] | None:
    """Detect primary audio player capable of playing neural MP3 output."""
    return select_audio_command(".mp3")


@dataclass
class _PlaybackRun:
    stopped_by_user: bool = False
    win_stop: threading.Event = field(default_factory=threading.Event)


class AudioPlayer:
    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._active_run: _PlaybackRun | None = None
        self._stop_event: asyncio.Event | None = None

    async def play_and_wait(self, audio_path: Path) -> None:
        backend = os.environ.get("SAYBACK_AUDIO_BACKEND", "auto").strip().lower()
        if backend == "null":
            self._stop_event = asyncio.Event()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=0.03)
            except asyncio.TimeoutError:
                pass
            finally:
                self._stop_event = None
            return

        await self.stop()
        run = _PlaybackRun()
        self._active_run = run

        try:
            if sys.platform == "win32" and backend in ("auto", "winmm"):
                await asyncio.to_thread(self._play_winmm_sync, audio_path, run)
                return

            cmd_base = select_audio_command(audio_path.suffix)
            if not cmd_base:
                raise RuntimeError(
                    f"No supported audio player found for '{audio_path.suffix or '.mp3'}'. "
                    "Install 'mpv', 'ffmpeg' (ffplay), or 'mpg123'."
                )

            proc = await asyncio.create_subprocess_exec(
                *cmd_base,
                str(audio_path),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            self._proc = proc
            try:
                _, stderr_bytes = await proc.communicate()
            finally:
                if self._proc is proc:
                    self._proc = None

            if proc.returncode != 0 and not run.stopped_by_user:
                err_tail = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()
                if len(err_tail) > 240:
                    err_tail = err_tail[-240:]
                raise RuntimeError(
                    f"Audio player '{Path(cmd_base[0]).name}' exited with code {proc.returncode}"
                    + (f": {err_tail}" if err_tail else "")
                )
        finally:
            if self._active_run is run:
                self._active_run = None

    def _play_winmm_sync(self, audio_path: Path, run: _PlaybackRun) -> None:
        """Run full MCI open/play/poll/stop/close lifecycle on a single OS thread."""
        import ctypes

        winmm = ctypes.windll.winmm
        alias = f"sayback_{os.getpid()}_{uuid.uuid4().hex[:8]}"

        def mci(cmd: str) -> tuple[int, str]:
            buf = ctypes.create_unicode_buffer(256)
            rc = int(winmm.mciSendStringW(cmd, buf, 255, 0))
            return rc, buf.value.strip()

        def mci_err_text(code: int) -> str:
            ebuf = ctypes.create_unicode_buffer(256)
            if winmm.mciGetErrorStringW(code, ebuf, 255):
                return f"{ebuf.value.strip()} (code {code})"
            return f"code {code}"

        ext = audio_path.suffix.lower()
        if ext == ".wav":
            open_cmd = f'open "{audio_path}" type waveaudio alias {alias}'
        elif ext in (".mp3", ".mpeg", ".m4a", ".aac"):
            open_cmd = f'open "{audio_path}" type mpegvideo alias {alias}'
        else:
            open_cmd = f'open "{audio_path}" alias {alias}'

        err, _ = mci(open_cmd)
        if err != 0 and " type " in open_cmd:
            err, _ = mci(f'open "{audio_path}" alias {alias}')
        if err != 0:
            raise RuntimeError(f"Windows MCI failed to open '{audio_path.name}': {mci_err_text(err)}")

        try:
            play_err, _ = mci(f"play {alias}")
            if play_err != 0:
                raise RuntimeError(f"Windows MCI failed to play '{audio_path.name}': {mci_err_text(play_err)}")

            while not run.win_stop.is_set():
                st_err, mode_raw = mci(f"status {alias} mode")
                if st_err != 0:
                    raise RuntimeError(f"Windows MCI status failed: {mci_err_text(st_err)}")
                mode = mode_raw.lower()
                if not mode:
                    raise RuntimeError("Windows MCI returned empty playback status")
                if mode not in ("playing", "seeking"):
                    break
                run.win_stop.wait(0.05)

            if run.win_stop.is_set():
                mci(f"stop {alias}")
        finally:
            mci(f"stop {alias}")
            mci(f"close {alias}")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        run = self._active_run
        if run is not None:
            run.stopped_by_user = True
            run.win_stop.set()
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
