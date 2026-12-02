from __future__ import annotations

import asyncio
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from sayback.chunker import chunk_text
from sayback.cli import main as cli_main
from sayback.daemon import SaybackDaemon, send_daemon_command, validate_daemon_endpoint
from sayback.lang import detect_anchor_language, resolve_voice
from sayback.mcp_server import run_mcp_stdio
from sayback.paths import atomic_write_json, get_runtime_dir
from sayback.player import AudioPlayer, select_audio_command
from sayback.sanitizer import sanitize_for_speech
from sayback.tts import TTSManager, build_system_tts_spec

BT = "\x60"
FENCE = BT * 3
FENCE4 = BT * 4


def _with_temp_env(**overrides: str):
    """Context manager helper for isolated SAYBACK_* env tests."""
    class _EnvCtx:
        def __enter__(self) -> Path:
            self._tmp = tempfile.TemporaryDirectory()
            self._backup: dict[str, str | None] = {}
            env_map = {
                "SAYBACK_HOME": self._tmp.name,
                "SAYBACK_AUDIO_BACKEND": "null",
                "SAYBACK_TTS_ENGINE": "mock",
            }
            env_map.update(overrides)
            for k, v in env_map.items():
                self._backup[k] = os.environ.get(k)
                os.environ[k] = v
            return Path(self._tmp.name)

        def __exit__(self, exc_type, exc, tb) -> None:
            try:
                send_daemon_command({"cmd": "shutdown"}, auto_spawn=False)
                time.sleep(0.15)
            except Exception:
                pass
            for k, v in self._backup.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self._tmp.cleanup()

    return _EnvCtx()


class SaybackCoreTests(unittest.TestCase):
    def test_sanitizer_strips_code_diff_and_urls_keeps_identifiers(self) -> None:
        raw = (
            f"### بررسی تغییرات\n"
            f"در فایل {BT}src/sayback/mcp_server.py{BT} متغیر {BT}chunk_index{BT} اصلاح شد.\n"
            f"{FENCE}python\ndef secret_code():\n    return 42\n{FENCE}\n"
            f"diff --git a/foo.py b/foo.py\n"
            f"@@ -1,2 +1,2 @@\n"
            f"مستندات را در [راهنمای MCP](https://modelcontextprotocol.io/docs) ببینید یا https://example.com/long/url\n"
        )
        cleaned = sanitize_for_speech(raw)
        self.assertNotIn("secret_code", cleaned)
        self.assertNotIn("diff --git", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertIn("chunk index", cleaned)
        self.assertIn("راهنمای M C P", cleaned)

    def test_anchor_language_persian_with_heavy_english_identifiers(self) -> None:
        mixed = "در فایل src/sayback/daemon.py مقادیر chunk_index و max_retries در کلاس SaybackDaemon بررسی شدند."
        self.assertEqual(detect_anchor_language(mixed), "fa")
        self.assertEqual(resolve_voice("fa"), "fa-IR-FaridNeural")
        self.assertEqual(resolve_voice("fa", "dilara"), "fa-IR-DilaraNeural")

    def test_arabic_vs_persian_and_other_languages(self) -> None:
        ar = "تم تحديث الملف بنجاح في هذا المشروع ويمكنك المحاولة الآن."
        tr = "Bu dosyada önemli bir değişiklik yapıldı ve testler başarıyla geçti."
        de = "Die Konfiguration wurde überprüft und nicht verändert."
        en = "Updated the daemon socket handler to support atomic state persistence."
        self.assertEqual(detect_anchor_language(ar), "ar")
        self.assertEqual(detect_anchor_language(tr), "tr")
        self.assertEqual(detect_anchor_language(de), "de")
        self.assertEqual(detect_anchor_language(en), "en")

    def test_chunker_preserves_versions_and_splits_bullets(self) -> None:
        raw = sanitize_for_speech(
            "نسخه Python 3.13.17 در فایل config.json بررسی شد:\n"
            "- مورد اول با موفقیت روی سیستم تست شد\n"
            "- مورد دوم برای پشتیبانی از ویندوز و لینوکس اضافه شد\n"
            "- مورد سوم حافظه وضعیت را روی دیسک ذخیره می‌کند"
        )
        chunks = chunk_text(raw, min_chars=30, max_chars=120)
        self.assertGreaterEqual(len(chunks), 3)
        joined = " ".join(chunks)
        self.assertIn("3.13.17", joined)
        self.assertIn("config.json", joined)

    def test_daemon_pause_shutdown_and_persistent_resume_plus_mcp(self) -> None:
        with _with_temp_env():
            long_text = "\n".join(
                f"- این بند شماره {i} از متن آزمایشی طولانی برای بررسی توقف و ادامه پلیر صوتی است."
                for i in range(1, 8)
            )
            r1 = send_daemon_command({"cmd": "speak", "text": long_text})
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["lang"], "fa")
            self.assertGreaterEqual(r1["total_chunks"], 4)

            r_pause = send_daemon_command({"cmd": "pause"})
            self.assertEqual(r_pause["status"], "paused")
            saved_chunk = r_pause["chunk"]

            send_daemon_command({"cmd": "shutdown"})
            time.sleep(0.2)

            r_resume = send_daemon_command({"cmd": "resume"})
            self.assertTrue(r_resume["ok"])
            self.assertEqual(r_resume["status"], "playing")
            self.assertEqual(r_resume["chunk"], saved_chunk)

            mcp_in = (
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
                + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                + "\n"
            )
            proc = subprocess.run(
                [sys.executable, "-m", "sayback.cli", "mcp"],
                input=mcp_in,
                text=True,
                capture_output=True,
                env=os.environ.copy(),
                timeout=10,
            )
            lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            tool_names = [t["name"] for t in lines[1]["result"]["tools"]]
            self.assertEqual(tool_names, ["speak", "control"])


class SaybackControllerAndExtensionTests(unittest.TestCase):
    def test_voice_catalog_and_all_aliases_cover_12_languages(self) -> None:
        from sayback.lang import VOICE_ALIASES, VOICE_CATALOG, get_voice_catalog_payload, resolve_voice

        payload = get_voice_catalog_payload()
        self.assertEqual(len(VOICE_CATALOG), 12)
        self.assertEqual(len(payload), 12)
        self.assertGreaterEqual(len(VOICE_ALIASES), 24)
        for alias, expected in VOICE_ALIASES.items():
            self.assertEqual(resolve_voice("en", requested_voice=alias), expected)
        self.assertEqual(resolve_voice("en", requested_voice="ja-JP-NanamiNeural"), "ja-JP-NanamiNeural")

    def test_controller_key_mapping_rate_step_and_frame_render(self) -> None:
        from sayback.controller import format_controller_frame, map_key_to_action, step_rate

        self.assertEqual(map_key_to_action(" "), "toggle")
        self.assertEqual(map_key_to_action("\x1b[D"), "prev")
        self.assertEqual(map_key_to_action("LEFT"), "prev")
        self.assertEqual(map_key_to_action("\x1b[C"), "next")
        self.assertEqual(map_key_to_action("RIGHT"), "next")
        self.assertEqual(map_key_to_action("r"), "replay")
        self.assertEqual(map_key_to_action("s"), "stop")
        self.assertEqual(map_key_to_action("+"), "rate_up")
        self.assertEqual(map_key_to_action("-"), "rate_down")
        self.assertEqual(map_key_to_action("ESC"), "quit")
        self.assertEqual(map_key_to_action("q"), "quit")

        self.assertEqual(step_rate("+10%", 1), "+20%")
        self.assertEqual(step_rate("+10%", -1), "+0%")
        self.assertEqual(step_rate("+30%", 1), "+30%")
        self.assertEqual(step_rate("-20%", -1), "-20%")

        frame = format_controller_frame(
            {
                "status": "playing",
                "daemon_alive": True,
                "chunk": 3,
                "total_chunks": 12,
                "lang": "fa",
                "voice": "fa-IR-FaridNeural",
                "rate": "+10%",
                "current_text": "سلام این یک تست بند سوم است.",
                "last_error": "Network unreachable",
            },
            width=72,
            note="toggle -> playing",
        )
        self.assertIn("[PLAYING]", frame)
        self.assertIn("3/12 (25%)", frame)
        self.assertIn("fa-IR-FaridNeural", frame)
        self.assertIn("Warning", frame)
        self.assertIn("Last action: toggle -> playing", frame)

    def test_cli_voices_json_and_controller_once(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["voices", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(len(data), 12)
        self.assertIn("fa", {x["lang"] for x in data})
        self.assertIn("ja", {x["lang"] for x in data})

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(["controller", "--once"])
        self.assertEqual(rc2, 0)
        self.assertIn("Sayback Live Controller", buf2.getvalue())

    def test_vscode_extension_manifest_and_international_ui(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        pkg = json.loads((repo_root / "editors" / "vscode" / "package.json").read_text(encoding="utf-8"))
        ext_js = (repo_root / "editors" / "vscode" / "extension.js").read_text(encoding="utf-8")

        self.assertIn("panel", pkg["contributes"]["viewsContainers"])
        self.assertNotIn("activitybar", pkg["contributes"]["viewsContainers"])
        self.assertEqual(pkg["contributes"]["configuration"]["properties"]["sayback.statusBarSide"]["default"], "right")
        self.assertIn(r'dir=\"auto\"', ext_js)
        self.assertIn("Auto (Detect 12 Languages)", ext_js)
        self.assertNotIn("در حال پخش", ext_js)
        self.assertNotIn("بند قبلی", ext_js)


class SaybackSecurityAndConcurrencyTests(unittest.TestCase):
    def test_concurrent_speak_serialized_by_lock(self) -> None:
        with _with_temp_env():
            async def run() -> tuple[dict, dict, int]:
                d = SaybackDaemon()
                try:
                    t1 = asyncio.create_task(
                        d.handle_command({"cmd": "speak", "text": "First English message for concurrency test."})
                    )
                    t2 = asyncio.create_task(
                        d.handle_command({"cmd": "speak", "text": "پیام دوم فارسی برای تست هم‌زمانی دیمن."})
                    )
                    r1, r2 = await asyncio.gather(t1, t2)
                    self.assertEqual(len(d.chunks), len(d.chunk_meta))
                    return r1, r2, len(d.chunks)
                finally:
                    await d._cancel_playback(cancel_prefetch=True)

            r1, r2, n_chunks = asyncio.run(run())
            self.assertTrue(r1["ok"] and r2["ok"])
            self.assertGreaterEqual(n_chunks, 1)

    def test_multilingual_enqueue_preserves_independent_language_and_voice(self) -> None:
        with _with_temp_env():
            async def run() -> None:
                d = SaybackDaemon()
                try:
                    r1 = await d.handle_command(
                        {"cmd": "speak", "text": "First message is strictly in English language for testing."}
                    )
                    self.assertEqual(r1["lang"], "en")
                    self.assertEqual(r1["voice"], "en-US-AndrewNeural")
                    await d.handle_command({"cmd": "pause"})

                    r2 = await d.handle_command(
                        {
                            "cmd": "speak",
                            "mode": "enqueue",
                            "text": "پیام دوم کاملاً به زبان فارسی است و باید با صدای فرید خوانده شود.",
                        }
                    )
                    self.assertTrue(r2["ok"])
                    self.assertEqual(r2["total_chunks"], 2)
                    self.assertEqual(d.chunk_meta[0]["lang"], "en")
                    self.assertEqual(d.chunk_meta[1]["lang"], "fa")
                    self.assertEqual(d.chunk_meta[1]["voice"], "fa-IR-FaridNeural")

                    r_next = await d.handle_command({"cmd": "next"})
                    self.assertEqual(r_next["chunk"], 2)
                    self.assertEqual(r_next["lang"], "fa")
                    self.assertEqual(r_next["voice"], "fa-IR-FaridNeural")
                finally:
                    await d._cancel_playback(cancel_prefetch=True)

            asyncio.run(run())

    def test_tts_singleflight_deduplicates_concurrent_synthesis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = TTSManager(Path(tmp))
            mgr.mode = "edge"
            calls = 0

            async def fake_edge(text: str, voice: str, rate: str, out_path: Path) -> None:
                nonlocal calls
                calls += 1
                await asyncio.sleep(0.05)
                out_path.write_bytes(b"ID3" + b"\x00" * 256)
                if sys.platform != "win32":
                    os.chmod(out_path, 0o600)

            mgr._synth_edge = fake_edge  # type: ignore[method-assign]

            async def run() -> list[Path]:
                return await asyncio.gather(
                    *[mgr.synthesize("Same chunk text", "en-US-AndrewNeural", "+10%", "en") for _ in range(5)]
                )

            paths = asyncio.run(run())
            self.assertEqual(calls, 1)
            self.assertEqual(len(set(paths)), 1)
            self.assertTrue(paths[0].is_file())
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(paths[0].stat().st_mode), 0o600)

    def test_tts_offline_circuit_breaker_skips_repeated_network_waits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = TTSManager(Path(tmp))
            mgr.mode = "auto"
            mgr.cooldown_seconds = 60.0
            edge_calls = 0
            sys_calls = 0

            async def failing_edge(text: str, voice: str, rate: str, out_path: Path) -> None:
                nonlocal edge_calls
                edge_calls += 1
                raise OSError("network offline")

            def fake_system(text: str, lang: str, out_path: Path) -> None:
                nonlocal sys_calls
                sys_calls += 1
                out_path.write_bytes(b"RIFF" + b"\x00" * 128)

            mgr._synth_edge = failing_edge  # type: ignore[method-assign]
            mgr._synth_system = fake_system  # type: ignore[method-assign]

            async def run() -> None:
                await mgr.synthesize("Chunk one offline test.", "en-US-AndrewNeural", "+10%", "en")
                first_edge_calls = edge_calls
                self.assertEqual(first_edge_calls, 2)  # 1 initial + 1 retry
                self.assertIn("offline", mgr.last_warning.lower())

                await mgr.synthesize("Chunk two offline test.", "en-US-AndrewNeural", "+10%", "en")
                # Circuit breaker is open: must NOT call edge-tts again
                self.assertEqual(edge_calls, first_edge_calls)
                self.assertEqual(sys_calls, 2)

            asyncio.run(run())

    def test_daemon_socket_handles_message_over_64kb_and_req_id_idempotency(self) -> None:
        with _with_temp_env():
            big_text = " ".join(f"Sentence number {i} is here for large socket test." for i in range(1800))
            self.assertGreater(len(big_text.encode("utf-8")), 75_000)

            r_big = send_daemon_command({"cmd": "speak", "text": big_text})
            self.assertTrue(r_big["ok"])
            self.assertGreater(r_big["total_chunks"], 20)

            send_daemon_command({"cmd": "pause"})
            base_chunk = send_daemon_command({"cmd": "status"})["chunk"]

            req_id = "idemp-next-001"
            r_n1 = send_daemon_command({"cmd": "next", "req_id": req_id})
            r_n2 = send_daemon_command({"cmd": "next", "req_id": req_id})
            self.assertTrue(r_n1["ok"] and r_n2["ok"])
            self.assertEqual(r_n1["chunk"], base_chunk + 1)
            self.assertEqual(r_n2["chunk"], base_chunk + 1)

    def test_audio_player_raises_on_nonzero_exit_and_captures_stderr(self) -> None:
        if sys.platform == "win32":
            return
        with tempfile.TemporaryDirectory() as tmp:
            fake_audio = Path(tmp) / "sample.mp3"
            fake_audio.write_bytes(b"not-valid-audio")
            player = AudioPlayer()
            fail_cmd = [sys.executable, "-c", "import sys; sys.stderr.write('codec decode failure'); sys.exit(2)"]
            with mock.patch.dict(os.environ, {"SAYBACK_AUDIO_BACKEND": "auto"}), mock.patch(
                "sayback.player.select_audio_command", return_value=fail_cmd
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    asyncio.run(player.play_and_wait(fake_audio))
            self.assertIn("code 2", str(ctx.exception))
            self.assertIn("codec decode failure", str(ctx.exception))

    def test_linux_audio_player_format_compatibility(self) -> None:
        with mock.patch("sayback.player.sys.platform", "linux"), mock.patch.dict(
            os.environ, {"SAYBACK_AUDIO_BACKEND": "auto"}
        ):
            # Only paplay available: must NOT pick paplay for .mp3, but CAN pick it for .wav
            with mock.patch("sayback.player.shutil.which", side_effect=lambda name: "/usr/bin/paplay" if name == "paplay" else None):
                self.assertIsNone(select_audio_command(".mp3"))
                self.assertEqual(select_audio_command(".wav"), ["paplay"])

            # Only mpg123 available: must pick for .mp3, NOT for .wav
            with mock.patch("sayback.player.shutil.which", side_effect=lambda name: "/usr/bin/mpg123" if name == "mpg123" else None):
                self.assertEqual(select_audio_command(".mp3"), ["mpg123", "-q"])
                self.assertIsNone(select_audio_command(".wav"))

    def test_system_tts_blocks_command_injection_including_curly_quotes_and_flags(self) -> None:
        evil = "Hello ’; Start-Process calc; $(whoami) `id` -v evil"
        out_tmp = Path("/tmp/test_out.wav")

        argv_win, stdin_win, env_win = build_system_tts_spec(evil, "en", out_tmp, platform_name="win32")
        self.assertNotIn(evil, " ".join(argv_win))
        self.assertNotIn("Start-Process", " ".join(argv_win))
        self.assertEqual(stdin_win, evil.encode("utf-8"))
        self.assertEqual(env_win["SAYBACK_TTS_OUT"], str(out_tmp))

        argv_mac, stdin_mac, _ = build_system_tts_spec("-v Zarvox hi", "en", out_tmp, platform_name="darwin")
        self.assertIn("-f", argv_mac)
        self.assertNotIn("-v", argv_mac)
        self.assertEqual(stdin_mac, b"-v Zarvox hi")

        argv_lin, stdin_lin, _ = build_system_tts_spec("-v bad hi", "en", out_tmp, platform_name="linux")
        self.assertIn("--stdin", argv_lin)
        self.assertEqual(stdin_lin, b"-v bad hi")

    def test_privacy_permissions_no_history_and_loopback_host_validation(self) -> None:
        with self.assertRaises(ValueError):
            validate_daemon_endpoint({"host": "0.0.0.0", "port": 1234, "token": "a" * 32})
        with self.assertRaises(ValueError):
            validate_daemon_endpoint({"host": "evil.example.com", "port": 1234, "token": "a" * 32})
        with self.assertRaises(ValueError):
            validate_daemon_endpoint({"host": "127.0.0.1", "port": 70000, "token": "a" * 32})
        with self.assertRaises(ValueError):
            validate_daemon_endpoint({"host": "127.0.0.1", "port": 1234, "token": "short"})
        self.assertEqual(
            validate_daemon_endpoint({"host": "127.0.0.1", "port": 4321, "token": "x" * 24}),
            ("127.0.0.1", 4321, "x" * 24),
        )

        with _with_temp_env() as tmp:
            runtime = get_runtime_dir()
            st_file = runtime / "state.json"
            atomic_write_json(st_file, {"status": "idle", "chunks": []}, private=True)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(st_file.stat().st_mode), 0o600)

            send_daemon_command({"cmd": "speak", "text": "Privacy state check message."})
            data = json.loads((tmp / "state.json").read_text(encoding="utf-8"))
            self.assertNotIn("history", data)

    def test_cli_corrupt_state_clear_hook_and_double_dash_say(self) -> None:
        with _with_temp_env() as tmp:
            # 1. Corrupt state.json must not crash status
            (tmp / "state.json").write_text("{corrupt json", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["--json", "status"])
            self.assertEqual(rc, 0)
            st = json.loads(buf.getvalue())
            self.assertTrue(st["ok"])

            # 2. say with -- before leading dash text
            buf_say = io.StringIO()
            with redirect_stdout(buf_say):
                rc_say = cli_main(["--json", "say", "--", "-leading dash message works"])
            self.assertEqual(rc_say, 0)
            self.assertTrue(json.loads(buf_say.getvalue())["ok"])

            # 3. clear removes state.json and cached audio
            buf_clr = io.StringIO()
            with redirect_stdout(buf_clr):
                rc_clr = cli_main(["--json", "clear"])
            self.assertEqual(rc_clr, 0)
            self.assertFalse((tmp / "state.json").exists())

            # 4. hook with stop_hook_active=True must exit 0 without speaking
            with mock.patch("sys.stdin", io.StringIO(json.dumps({"stop_hook_active": True, "last_assistant_message": "skip"}))):
                self.assertEqual(cli_main(["hook"]), 0)
            self.assertFalse((tmp / "state.json").exists())

            # 5. hook fallback to transcript_path
            transcript = tmp / "transcript.jsonl"
            transcript.write_text(
                json.dumps({"role": "user", "content": "hi"}) + "\n"
                + json.dumps({"role": "assistant", "content": [{"type": "text", "text": "Transcript fallback spoke."}]}) + "\n",
                encoding="utf-8",
            )
            with mock.patch("sys.stdin", io.StringIO(json.dumps({"transcript_path": str(transcript)}))):
                self.assertEqual(cli_main(["hook"]), 0)
            self.assertTrue((tmp / "state.json").exists())

    def test_sanitizer_generics_4fence_diff_body_ansi_paths_and_code_only(self) -> None:
        raw = (
            f"\x1b[32mOK\x1b[0m نوع {BT}Vec<u8>{BT} و List<String> در فایل src/core/engine/worker.py بررسی شد.\n"
            f"<div>تگ واقعی</div>\n"
            f"{FENCE4}markdown\n{FENCE}python\nprint('nested')\n{FENCE}\n{FENCE4}\n"
            f"diff --git a/a.py b/a.py\n"
            f"@@ -1,2 +1,2 @@\n"
            f"-old_removed_secret_line()\n"
            f"+new_added_secret_line()\n"
            f"\nادامه توضیح انسانی.\n"
            f"{FENCE}python\nunclosed_secret_fn()\n"
        )
        cleaned = sanitize_for_speech(raw)
        self.assertIn("Vec<u8>", cleaned)
        self.assertIn("List<String>", cleaned)
        self.assertIn("worker.py", cleaned)
        self.assertNotIn("src/core/engine", cleaned)
        self.assertNotIn("<div>", cleaned)
        self.assertNotIn("nested", cleaned)
        self.assertNotIn("old_removed_secret_line", cleaned)
        self.assertNotIn("new_added_secret_line", cleaned)
        self.assertNotIn("unclosed_secret_fn", cleaned)
        self.assertNotIn("\x1b", cleaned)
        self.assertIn("ادامه توضیح انسانی", cleaned)

        only_code = f"{FENCE}python\nx = 1\n{FENCE}"
        self.assertEqual(sanitize_for_speech(only_code), "Code block omitted.")

    def test_chunker_cjk_without_spaces_and_abbreviations(self) -> None:
        ja = "これは最初の文です。これは二番目の文です！三番目の文もあります、そして長い説明が続きます。"
        chunks = chunk_text(ja, min_chars=5, max_chars=24)
        self.assertGreaterEqual(len(chunks), 3)
        for ch in chunks:
            self.assertLessEqual(len(ch), 24)

        no_punct_zh = "这是一段完全没有标点符号也没有空格的超长中文测试文本用来验证最大长度限制是否真正生效"
        zh_chunks = chunk_text(no_punct_zh, min_chars=5, max_chars=18)
        self.assertGreaterEqual(len(zh_chunks), 2)
        for ch in zh_chunks:
            self.assertLessEqual(len(ch), 18)

        abbr = "Use e.g. Dr. Smith's parser for i.e. fast checks. Next sentence starts here."
        abbr_chunks = chunk_text(abbr, min_chars=10, max_chars=120)
        self.assertIn("e.g. Dr. Smith's parser", abbr_chunks[0])

    def test_mcp_server_malformed_inputs_and_utf8(self) -> None:
        raw_in = (
            b"Content-Length: notanumber\r\n\r\n"
            b"Content-Length: -5\r\n\r\n"
            b"{invalid json\n"
            + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": "bad"}).encode("utf-8")
            + b"\n"
            + json.dumps({"jsonrpc": "2.0", "id": 8, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}).encode("utf-8")
            + b"\n"
        )
        out_buf = io.BytesIO()
        rc = run_mcp_stdio(in_stream=io.BytesIO(raw_in), out_stream=out_buf)
        self.assertEqual(rc, 0)
        text = out_buf.getvalue().decode("utf-8")
        self.assertIn("-32600", text)
        self.assertIn("-32700", text)
        self.assertIn("-32602", text)
        self.assertIn('"id": 8', text)

    def test_vscode_extension_security_a11y_and_package_metadata(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        pyproj = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("Development Status :: 3 - Alpha", pyproj)

        pkg = json.loads((repo_root / "editors" / "vscode" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg.get("extensionKind"), ["ui"])
        exe_prop = pkg["contributes"]["configuration"]["properties"]["sayback.executablePath"]
        self.assertEqual(exe_prop.get("scope"), "machine")
        self.assertTrue(exe_prop.get("restricted"))
        self.assertEqual(pkg["capabilities"]["untrustedWorkspaces"]["supported"], "limited")

        ext_js = (repo_root / "editors" / "vscode" / "extension.js").read_text(encoding="utf-8")
        self.assertIn('require("crypto")', ext_js)
        self.assertIn("crypto.randomBytes", ext_js)
        self.assertIn("vscode.workspace.isTrusted", ext_js)
        self.assertIn(r'"\\u003c"', ext_js)
        self.assertIn("accessibilityInformation", ext_js)
        self.assertIn(r'role=\"progressbar\"', ext_js)
        self.assertIn("aria-live", ext_js)
        self.assertIn("aria-pressed", ext_js)
        self.assertIn("aria-label", ext_js)
        self.assertIn("req_id", ext_js)
        self.assertIn("timeout_after_send", ext_js)

        build_py = (repo_root / "scripts" / "build_vsix.py").read_text(encoding="utf-8")
        self.assertNotIn('Value="ui,workspace"', build_py)


class SaybackTextAndProtocolRegressionTests(unittest.TestCase):
    def test_chunker_preserves_sentence_periods_initials_and_years(self) -> None:
        merged = chunk_text("First short note. Second short note.", min_chars=38, max_chars=240)
        self.assertEqual(merged, ["First short note. Second short note."])

        split_year = chunk_text("In 2024. Then we upgraded Python 3.13.17 for $5.99.", min_chars=5, max_chars=240)
        self.assertEqual(split_year, ["In 2024.", "Then we upgraded Python 3.13.17 for $5.99."])

        initials = chunk_text(
            "Dr. J. R. R. Tolkien lived in the U.K. and U.S.A. during 1950. Next sentence starts here.",
            min_chars=10,
            max_chars=240,
        )
        self.assertEqual(
            initials,
            [
                "Dr. J. R. R. Tolkien lived in the U.K. and U.S.A. during 1950.",
                "Next sentence starts here.",
            ],
        )

    def test_sanitizer_path_shortener_preserves_slashes_and_dates(self) -> None:
        prose = (
            "Check input/output/error streams, read/write/execute flags, React/Next.js, "
            "/dev/null, and 12/25/2024 before editing /Users/alice/projects/sayback/src/daemon.py, "
            "~/projects/sayback/README.md, ./scripts/build_vsix.py, or src/core/engine/worker.py."
        )
        cleaned = sanitize_for_speech(prose)
        self.assertIn("input/output/error", cleaned)
        self.assertIn("read/write/execute", cleaned)
        self.assertIn("React/Next.js", cleaned)
        self.assertIn("/dev/null", cleaned)
        self.assertIn("12/25/2024", cleaned)
        self.assertIn("daemon.py", cleaned)
        self.assertNotIn("/Users/alice", cleaned)
        self.assertIn("README.md", cleaned)
        self.assertIn("build vsix.py", cleaned)
        self.assertIn("worker.py.", cleaned)

    def test_sanitizer_preserves_math_tilde_and_dunders_strips_markdown_emphasis(self) -> None:
        raw = (
            f"Compute 2 * 3 = 6 in ~5 minutes inside __init__ or {BT}__init__{BT} and {BT}**kwargs{BT}, "
            f"with **bold phrase**, *italic word*, ~~old text~~, __Important Note__, and _subtle_."
        )
        cleaned = sanitize_for_speech(raw)
        self.assertIn("2 * 3 = 6", cleaned)
        self.assertIn("~5 minutes", cleaned)
        self.assertGreaterEqual(cleaned.count("__init__"), 2)
        self.assertIn("**kwargs", cleaned)
        self.assertIn("bold phrase", cleaned)
        self.assertNotIn("**bold", cleaned)
        self.assertIn("italic word", cleaned)
        self.assertNotIn("*italic", cleaned)
        self.assertIn("old text", cleaned)
        self.assertNotIn("~~", cleaned)
        self.assertIn("Important Note", cleaned)
        self.assertNotIn("__Important", cleaned)
        self.assertIn("subtle", cleaned)
        self.assertNotIn("_subtle_", cleaned)

    def test_daemon_socket_non_ascii_token_and_generic_error_masking(self) -> None:
        with _with_temp_env():
            async def run() -> None:
                d = SaybackDaemon()
                srv = await asyncio.start_server(d._client_handler, host="127.0.0.1", port=0)
                port = srv.sockets[0].getsockname()[1]

                async def send_raw(payload: bytes) -> dict:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    try:
                        writer.write(payload)
                        await writer.drain()
                        line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                        return json.loads(line.decode("utf-8"))
                    finally:
                        writer.close()
                        await writer.wait_closed()

                try:
                    r_utf8 = await send_raw(
                        (json.dumps({"cmd": "ping", "token": "توکن-غیر-اسکی"}, ensure_ascii=False) + "\n").encode("utf-8")
                    )
                    self.assertEqual(r_utf8, {"ok": False, "error": "unauthorized"})

                    r_surr = await send_raw(b'{"cmd": "ping", "token": "\\ud800"}\n')
                    self.assertEqual(r_surr, {"ok": False, "error": "unauthorized"})

                    r_bad = await send_raw(b"{corrupt json\n")
                    self.assertEqual(r_bad, {"ok": False, "error": "invalid request"})

                    async def boom(_req: dict) -> dict:
                        raise RuntimeError("sensitive_internal_detail_xyz")

                    d.handle_command = boom  # type: ignore[method-assign]
                    r_err = await send_raw(
                        (json.dumps({"cmd": "ping", "token": d.token}) + "\n").encode("utf-8")
                    )
                    self.assertEqual(r_err, {"ok": False, "error": "internal server error"})
                    self.assertNotIn("sensitive_internal_detail_xyz", json.dumps(r_err))
                    self.assertIn("sensitive_internal_detail_xyz", d.log_path.read_text(encoding="utf-8"))
                finally:
                    srv.close()
                    await srv.wait_closed()
                    await d._cancel_playback(cancel_prefetch=True)

            asyncio.run(run())

    def test_mcp_protocol_version_negotiation(self) -> None:
        from sayback.mcp_server import DEFAULT_MCP_PROTOCOL_VERSION, _handle_rpc

        r_ok = _handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
        assert r_ok is not None
        self.assertEqual(r_ok["result"]["protocolVersion"], "2025-03-26")

        r_unknown = _handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "9999-99-99"}})
        assert r_unknown is not None
        self.assertEqual(r_unknown["result"]["protocolVersion"], DEFAULT_MCP_PROTOCOL_VERSION)

        r_non_str = _handle_rpc({"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": 12345}})
        assert r_non_str is not None
        self.assertEqual(r_non_str["result"]["protocolVersion"], DEFAULT_MCP_PROTOCOL_VERSION)


if __name__ == "__main__":
    unittest.main()
