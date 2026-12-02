"use strict";

const vscode = require("vscode");
const fs = require("fs");
const path = require("path");
const os = require("os");
const net = require("net");
const cp = require("child_process");
const crypto = require("crypto");

const INSTALL_GUIDE_URL = "https://github.com/ELLPAA/sayback#installation";
const SOCKET_TIMEOUT_MS = 2500;
const SOCKET_MAX_BYTES = 16 * 1024 * 1024;

const DEFAULT_VOICE_CATALOG = [
  { lang: "en", label: "English", default: "en-US-AndrewNeural", male: "en-US-AndrewNeural", female: "en-US-AriaNeural" },
  { lang: "fa", label: "Persian (Farsi)", default: "fa-IR-FaridNeural", male: "fa-IR-FaridNeural", female: "fa-IR-DilaraNeural" },
  { lang: "ar", label: "Arabic", default: "ar-SA-HamedNeural", male: "ar-SA-HamedNeural", female: "ar-EG-SalmaNeural" },
  { lang: "tr", label: "Turkish", default: "tr-TR-AhmetNeural", male: "tr-TR-AhmetNeural", female: "tr-TR-EmelNeural" },
  { lang: "de", label: "German", default: "de-DE-ConradNeural", male: "de-DE-ConradNeural", female: "de-DE-KatjaNeural" },
  { lang: "fr", label: "French", default: "fr-FR-HenriNeural", male: "fr-FR-HenriNeural", female: "fr-FR-DeniseNeural" },
  { lang: "es", label: "Spanish", default: "es-ES-AlvaroNeural", male: "es-ES-AlvaroNeural", female: "es-ES-ElviraNeural" },
  { lang: "ru", label: "Russian", default: "ru-RU-DmitryNeural", male: "ru-RU-DmitryNeural", female: "ru-RU-SvetlanaNeural" },
  { lang: "zh", label: "Chinese", default: "zh-CN-YunxiNeural", male: "zh-CN-YunxiNeural", female: "zh-CN-XiaoxiaoNeural" },
  { lang: "ja", label: "Japanese", default: "ja-JP-KeitaNeural", male: "ja-JP-KeitaNeural", female: "ja-JP-NanamiNeural" },
  { lang: "ko", label: "Korean", default: "ko-KR-InJoonNeural", male: "ko-KR-InJoonNeural", female: "ko-KR-SunHiNeural" },
  { lang: "hi", label: "Hindi", default: "hi-IN-MadhurNeural", male: "hi-IN-MadhurNeural", female: "hi-IN-SwaraNeural" }
];

const VOICE_ALIAS_MAP = {
  andrew: "en-US-AndrewNeural",
  aria: "en-US-AriaNeural",
  farid: "fa-IR-FaridNeural",
  dilara: "fa-IR-DilaraNeural",
  hamed: "ar-SA-HamedNeural",
  salma: "ar-EG-SalmaNeural",
  ahmet: "tr-TR-AhmetNeural",
  emel: "tr-TR-EmelNeural",
  conrad: "de-DE-ConradNeural",
  katja: "de-DE-KatjaNeural",
  henri: "fr-FR-HenriNeural",
  denise: "fr-FR-DeniseNeural",
  alvaro: "es-ES-AlvaroNeural",
  elvira: "es-ES-ElviraNeural",
  dmitry: "ru-RU-DmitryNeural",
  svetlana: "ru-RU-SvetlanaNeural",
  yunxi: "zh-CN-YunxiNeural",
  xiaoxiao: "zh-CN-XiaoxiaoNeural",
  keita: "ja-JP-KeitaNeural",
  nanami: "ja-JP-NanamiNeural",
  injoon: "ko-KR-InJoonNeural",
  sunhi: "ko-KR-SunHiNeural",
  madhur: "hi-IN-MadhurNeural",
  swara: "hi-IN-SwaraNeural"
};

function getRuntimeDir() {
  const override = (process.env.SAYBACK_HOME || "").trim();
  if (override) {
    return override.startsWith("~") ? path.join(os.homedir(), override.slice(1)) : override;
  }
  if (process.platform === "win32") {
    const base = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    return path.join(base, "sayback");
  }
  const xdg = (process.env.XDG_CACHE_HOME || "").trim();
  return path.join(xdg || path.join(os.homedir(), ".cache"), "sayback");
}

function isFileExecutable(filePath) {
  try {
    const st = fs.statSync(filePath);
    if (!st.isFile()) {
      return false;
    }
    if (process.platform === "win32") {
      return true;
    }
    fs.accessSync(filePath, fs.constants.X_OK);
    return true;
  } catch (_) {
    return false;
  }
}

function resolveSaybackBin() {
  const exeNames = process.platform === "win32"
    ? ["sayback.exe", "sayback.cmd", "sayback.bat"]
    : ["sayback"];

  if (vscode.workspace.isTrusted) {
    const cfg = vscode.workspace.getConfiguration("sayback");
    const custom = (cfg.get("executablePath") || "").trim();
    if (custom) {
      const expanded = custom.startsWith("~") ? path.join(os.homedir(), custom.slice(1)) : custom;
      if (isFileExecutable(expanded)) {
        return { bin: expanded, found: true };
      }
    }
  }

  const dirs = [];
  const home = os.homedir();
  if (process.platform === "win32") {
    const localApp = process.env.LOCALAPPDATA || path.join(home, "AppData", "Local");
    const appData = process.env.APPDATA || path.join(home, "AppData", "Roaming");
    dirs.push(
      path.join(home, ".local", "bin"),
      path.join(localApp, "pipx", "bin"),
      path.join(localApp, "uv", "bin"),
      path.join(home, ".cargo", "bin"),
      path.join(appData, "Python", "Scripts")
    );
    for (const pyVer of ["Python313", "Python312", "Python311", "Python310"]) {
      dirs.push(
        path.join(appData, "Python", pyVer, "Scripts"),
        path.join(localApp, "Programs", "Python", pyVer, "Scripts")
      );
    }
  } else {
    dirs.push(
      path.join(home, ".local", "bin"),
      "/opt/homebrew/bin",
      "/usr/local/bin",
      "/usr/bin"
    );
  }

  const envPath = process.env.PATH || "";
  for (const seg of envPath.split(path.delimiter)) {
    const trimmed = seg.trim();
    if (trimmed) {
      dirs.push(trimmed);
    }
  }

  const seen = new Set();
  for (const dir of dirs) {
    if (seen.has(dir)) {
      continue;
    }
    seen.add(dir);
    for (const name of exeNames) {
      const candidate = path.join(dir, name);
      if (isFileExecutable(candidate)) {
        return { bin: candidate, found: true };
      }
    }
  }
  return { bin: exeNames[0], found: false };
}

function validateDaemonInfo(info) {
  if (!info || typeof info !== "object") {
    return null;
  }
  const host = String(info.host || "").trim();
  if (host !== "127.0.0.1") {
    return null;
  }
  const port = Number(info.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return null;
  }
  const token = String(info.token || "").trim();
  if (token.length < 16) {
    return null;
  }
  const pid = Number(info.pid || 0);
  return { host, port, token, pid };
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === "EPERM");
  }
}

function readValidDaemonInfo() {
  const daemonPath = path.join(getRuntimeDir(), "daemon.json");
  if (!fs.existsSync(daemonPath)) {
    return null;
  }
  try {
    const raw = JSON.parse(fs.readFileSync(daemonPath, "utf8"));
    const info = validateDaemonInfo(raw);
    if (!info) {
      return null;
    }
    if (info.pid > 0 && !isPidAlive(info.pid)) {
      return null;
    }
    return info;
  } catch (_) {
    return null;
  }
}

function fetchDynamicVoiceCatalog() {
  return new Promise((resolve) => {
    if (!vscode.workspace.isTrusted) {
      return resolve({ catalog: DEFAULT_VOICE_CATALOG, cliReachable: false, restricted: true });
    }
    const resolved = resolveSaybackBin();
    if (!resolved.found) {
      return resolve({ catalog: DEFAULT_VOICE_CATALOG, cliReachable: false, restricted: false });
    }
    cp.execFile(resolved.bin, ["voices", "--json"], { timeout: 2500 }, (err, stdout) => {
      if (err || !stdout) {
        return resolve({ catalog: DEFAULT_VOICE_CATALOG, cliReachable: false, restricted: false });
      }
      try {
        const parsed = JSON.parse(stdout);
        if (Array.isArray(parsed) && parsed.length > 0 && parsed[0].lang) {
          return resolve({ catalog: parsed, cliReachable: true, restricted: false });
        }
      } catch (_) {}
      resolve({ catalog: DEFAULT_VOICE_CATALOG, cliReachable: true, restricted: false });
    });
  });
}

function readDiskState() {
  const dir = getRuntimeDir();
  const statePath = path.join(dir, "state.json");
  const daemonAlive = readValidDaemonInfo() !== null;

  const emptyState = {
    status: "idle",
    daemonAlive,
    chunk: 0,
    total_chunks: 0,
    lang: "-",
    voice: "auto",
    voice_override: "auto",
    rate: "+10%",
    current_text: "",
    last_error: ""
  };

  if (!fs.existsSync(statePath)) {
    return emptyState;
  }
  try {
    const raw = JSON.parse(fs.readFileSync(statePath, "utf8"));
    if (!raw || typeof raw !== "object") {
      return emptyState;
    }
    const chunks = Array.isArray(raw.chunks) ? raw.chunks : [];
    const rawIdx = Number(raw.chunk_index || 0);
    const safeIdx = Number.isFinite(rawIdx) ? Math.trunc(rawIdx) : 0;
    const idx = Math.max(0, Math.min(chunks.length > 0 ? chunks.length - 1 : 0, safeIdx));
    let st = String(raw.status || "idle");
    if (!daemonAlive && st === "playing") {
      st = chunks.length > 0 ? "paused" : "idle";
    }
    return {
      status: st,
      daemonAlive,
      chunk: chunks.length > 0 ? idx + 1 : 0,
      total_chunks: chunks.length,
      lang: String(raw.lang || "-"),
      voice: String(raw.voice || "-"),
      voice_override: String(raw.voice_override || "auto"),
      rate: String(raw.rate || "+10%"),
      current_text: chunks.length > 0 ? String(chunks[idx] || "") : "",
      last_error: String(raw.last_error || "")
    };
  } catch (_) {
    return emptyState;
  }
}

function sendSocketCommand(payload) {
  return new Promise((resolve) => {
    const info = readValidDaemonInfo();
    if (!info) {
      return resolve({ ok: false, kind: "offline" });
    }
    const client = net.createConnection({ host: info.host, port: info.port });
    let buf = "";
    let totalBytes = 0;
    let sent = false;
    let done = false;

    const finish = (val) => {
      if (!done) {
        done = true;
        try { client.destroy(); } catch (_) {}
        resolve(val);
      }
    };

    client.setTimeout(SOCKET_TIMEOUT_MS, () => {
      finish({ ok: false, kind: sent ? "timeout_after_send" : "offline" });
    });
    client.on("error", () => {
      finish({ ok: false, kind: sent ? "error_after_send" : "offline" });
    });
    client.on("connect", () => {
      const msg = Object.assign({}, payload, { token: info.token });
      sent = true;
      client.write(JSON.stringify(msg) + "\n");
    });
    client.on("data", (chunk) => {
      totalBytes += chunk.length;
      if (totalBytes > SOCKET_MAX_BYTES) {
        return finish({ ok: false, kind: "error_after_send" });
      }
      buf += chunk.toString("utf8");
      if (buf.includes("\n")) {
        try {
          const parsed = JSON.parse(buf.trim().split("\n")[0]);
          finish({ ok: Boolean(parsed && parsed.ok), kind: "responded", data: parsed });
        } catch (_) {
          finish({ ok: false, kind: "error_after_send" });
        }
      }
    });
  });
}

function spawnCliFallback(bin, args) {
  return new Promise((resolve) => {
    cp.execFile(bin, args, { timeout: 6000 }, (err) => {
      if (err) {
        vscode.window.showWarningMessage("Sayback CLI error: " + err.message);
      }
      resolve();
    });
  });
}

async function dispatchSayback(payload, cliArgs) {
  const reqPayload = Object.assign(
    { req_id: crypto.randomBytes(8).toString("hex") },
    payload
  );
  const fast = await sendSocketCommand(reqPayload);
  if (fast.kind === "responded") {
    return fast.data;
  }
  if (fast.kind === "timeout_after_send" || fast.kind === "error_after_send") {
    // Request was already transmitted to a live daemon; never blindly re-execute non-idempotent commands.
    return null;
  }

  if (!vscode.workspace.isTrusted) {
    vscode.window.showWarningMessage(
      "Sayback: Trust this workspace to allow launching the local Sayback CLI."
    );
    return null;
  }

  const resolved = resolveSaybackBin();
  if (!resolved.found) {
    const choice = await vscode.window.showWarningMessage(
      "Sayback core CLI was not found. Install it with: pipx install sayback",
      "Open Install Guide"
    );
    if (choice === "Open Install Guide") {
      vscode.env.openExternal(vscode.Uri.parse(INSTALL_GUIDE_URL));
    }
    return null;
  }

  await spawnCliFallback(resolved.bin, cliArgs);
  return null;
}

class SaybackViewProvider {
  constructor(onAction) {
    this._view = null;
    this._onAction = onAction;
  }

  resolveWebviewView(webviewView) {
    this._view = webviewView;
    webviewView.webview.options = { enableScripts: true };
    const nonce = crypto.randomBytes(16).toString("hex");
    webviewView.webview.html = this._buildHtml(nonce);
    webviewView.webview.onDidReceiveMessage((msg) => {
      if (msg && this._onAction) {
        this._onAction(msg);
      }
    });
    webviewView.onDidDispose(() => {
      this._view = null;
    });
  }

  postState(stateObj) {
    if (this._view && this._view.visible) {
      this._view.webview.postMessage({ type: "state", data: stateObj });
    }
  }

  postVoices(catalog) {
    if (this._view) {
      this._view.webview.postMessage({ type: "voices", data: catalog });
    }
  }

  _buildHtml(nonce) {
    const initCatalogJson = JSON.stringify(DEFAULT_VOICE_CATALOG).replace(/</g, "\\u003c");
    const aliasJson = JSON.stringify(VOICE_ALIAS_MAP).replace(/</g, "\\u003c");
    return [
      "<!DOCTYPE html>",
      "<html lang=\"en\">",
      "<head>",
      "<meta charset=\"UTF-8\" />",
      "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-" + nonce + "';\" />",
      "<style>",
      ":root { --scale: 1.15; }",
      "* { box-sizing: border-box; }",
      "body { margin: 0; padding: calc(8px * var(--scale)); font-family: var(--vscode-font-family, system-ui, sans-serif); color: var(--vscode-foreground); background: var(--vscode-panel-background, var(--vscode-sideBar-background, var(--vscode-editor-background))); user-select: none; }",
      ".card { max-width: 920px; display: flex; flex-direction: column; gap: calc(8px * var(--scale)); border: 1px solid var(--vscode-panel-border, rgba(128,128,128,0.28)); border-radius: 8px; padding: calc(9px * var(--scale)); background: var(--vscode-editorWidget-background, rgba(128,128,128,0.06)); }",
      ".top-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: calc(11px * var(--scale)); }",
      ".status-group { display: inline-flex; align-items: center; gap: 6px; }",
      ".badge { padding: 2px 8px; border-radius: 999px; font-weight: 600; background: rgba(128,128,128,0.2); }",
      ".badge.playing { background: var(--vscode-button-background); color: var(--vscode-button-foreground); }",
      ".badge.paused { background: rgba(230, 160, 30, 0.28); }",
      ".meta { opacity: 0.78; font-size: calc(10.5px * var(--scale)); }",
      ".counter { font-variant-numeric: tabular-nums; opacity: 0.92; font-weight: 600; }",
      ".alert-box { display: none; padding: calc(6px * var(--scale)) calc(8px * var(--scale)); border-radius: 6px; border: 1px solid var(--vscode-inputValidation-warningBorder, #d9822b); background: var(--vscode-inputValidation-warningBackground, rgba(217,130,43,0.16)); font-size: calc(10.5px * var(--scale)); line-height: 1.45; gap: 8px; align-items: center; justify-content: space-between; flex-wrap: wrap; user-select: text; }",
      ".alert-box.visible { display: flex; }",
      ".alert-box.error { border-color: var(--vscode-inputValidation-errorBorder, #be1100); background: var(--vscode-inputValidation-errorBackground, rgba(190,17,0,0.16)); }",
      ".progress-track { width: 100%; height: calc(5px * var(--scale)); background: rgba(128,128,128,0.22); border-radius: 99px; overflow: hidden; }",
      ".progress-fill { height: 100%; width: 0%; background: var(--vscode-progressBar-background, #0078d4); transition: width 0.2s ease; }",
      ".transport { display: grid; grid-template-columns: 1fr 1.8fr 1fr 1fr 1fr; gap: calc(6px * var(--scale)); }",
      "button { appearance: none; border: 1px solid rgba(128,128,128,0.3); background: var(--vscode-button-secondaryBackground, rgba(128,128,128,0.18)); color: var(--vscode-button-secondaryForeground, var(--vscode-foreground)); border-radius: 6px; padding: calc(7px * var(--scale)) calc(6px * var(--scale)); cursor: pointer; font-size: calc(11.5px * var(--scale)); font-weight: 600; display: inline-flex; align-items: center; justify-content: center; gap: 5px; transition: filter 0.12s, transform 0.06s; }",
      "button:hover { filter: brightness(1.12); }",
      "button:focus-visible { outline: 2px solid var(--vscode-focusBorder, #007fd4); outline-offset: 1px; }",
      "button:active { transform: scale(0.97); }",
      "button.primary { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border-color: transparent; }",
      "button.active-chip { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border-color: transparent; }",
      "svg { width: calc(14px * var(--scale)); height: calc(14px * var(--scale)); fill: currentColor; flex-shrink: 0; }",
      ".text-box { font-size: calc(11.5px * var(--scale)); line-height: 1.55; padding: calc(7px * var(--scale)) calc(9px * var(--scale)); border-radius: 6px; background: rgba(128,128,128,0.1); min-height: calc(36px * var(--scale)); max-height: calc(100px * var(--scale)); overflow-y: auto; user-select: text; }",
      ".toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding-top: 6px; border-top: 1px solid rgba(128,128,128,0.18); font-size: calc(10.5px * var(--scale)); }",
      ".group { display: inline-flex; align-items: center; gap: 4px; flex-wrap: wrap; }",
      ".group-label { opacity: 0.78; margin-right: 2px; }",
      ".chip { padding: calc(2.5px * var(--scale)) calc(7px * var(--scale)); font-size: calc(10px * var(--scale)); border-radius: 4px; font-weight: 600; }",
      "select { background: var(--vscode-dropdown-background, var(--vscode-input-background)); color: var(--vscode-dropdown-foreground, var(--vscode-foreground)); border: 1px solid var(--vscode-dropdown-border, rgba(128,128,128,0.35)); border-radius: 4px; padding: calc(2.5px * var(--scale)) calc(6px * var(--scale)); font-size: calc(10.5px * var(--scale)); font-family: inherit; max-width: 240px; }",
      "@media (max-width: 420px) { .btn-text { display: none; } }",
      "</style>",
      "</head>",
      "<body>",
      "<div class=\"card\" role=\"region\" aria-label=\"Sayback Voice Player\">",
      "  <div class=\"top-row\">",
      "    <div class=\"status-group\">",
      "      <span id=\"statusBadge\" class=\"badge\" role=\"status\" aria-live=\"polite\">Ready</span>",
      "      <span id=\"metaInfo\" class=\"meta\"></span>",
      "    </div>",
      "    <span id=\"chunkLabel\" class=\"counter\" aria-live=\"polite\">Chunk 0 / 0</span>",
      "  </div>",
      "  <div id=\"coreAlert\" class=\"alert-box\" role=\"alert\">",
      "    <span id=\"coreAlertText\"></span>",
      "    <button id=\"installGuideBtn\" class=\"chip\" data-guide=\"1\" aria-label=\"Open Sayback installation guide\">Install Guide</button>",
      "  </div>",
      "  <div id=\"errorAlert\" class=\"alert-box error\" role=\"alert\" aria-live=\"assertive\">",
      "    <span id=\"errorAlertText\"></span>",
      "  </div>",
      "  <div id=\"progressBar\" class=\"progress-track\" role=\"progressbar\" aria-label=\"Playback progress\" aria-valuemin=\"0\" aria-valuemax=\"100\" aria-valuenow=\"0\"><div id=\"progressFill\" class=\"progress-fill\"></div></div>",
      "  <div class=\"transport\" role=\"group\" aria-label=\"Playback controls\">",
      "    <button data-cmd=\"prev\" title=\"Previous chunk\" aria-label=\"Previous chunk\"><svg aria-hidden=\"true\" viewBox=\"0 0 16 16\"><path d=\"M3 3h2v10H3V3zm3.5 5L13 13V3L6.5 8z\"/></svg><span class=\"btn-text\">Prev</span></button>",
      "    <button id=\"playBtn\" class=\"primary\" data-cmd=\"toggle\" title=\"Play or Pause\" aria-label=\"Play\" aria-pressed=\"false\"><span id=\"playIcon\" aria-hidden=\"true\"></span><span id=\"playLabel\">Play</span></button>",
      "    <button data-cmd=\"next\" title=\"Next chunk\" aria-label=\"Next chunk\"><span class=\"btn-text\">Next</span><svg aria-hidden=\"true\" viewBox=\"0 0 16 16\"><path d=\"M11 3h2v10h-2V3zM3 13l6.5-5L3 3v10z\"/></svg></button>",
      "    <button data-cmd=\"replay\" title=\"Replay message from start\" aria-label=\"Replay message from start\"><svg aria-hidden=\"true\" viewBox=\"0 0 16 16\"><path d=\"M8 3a5 5 0 1 0 4.546 2.914l1.354-.646A6.5 6.5 0 1 1 8 1.5V0l3.2 2.25L8 4.5V3z\"/></svg><span class=\"btn-text\">Replay</span></button>",
      "    <button data-cmd=\"stop\" title=\"Stop playback\" aria-label=\"Stop playback\"><svg aria-hidden=\"true\" viewBox=\"0 0 16 16\"><rect x=\"3.5\" y=\"3.5\" width=\"9\" height=\"9\" rx=\"1.2\"/></svg><span class=\"btn-text\">Stop</span></button>",
      "  </div>",
      "  <div id=\"chunkText\" class=\"text-box\" dir=\"auto\" aria-live=\"polite\" aria-atomic=\"true\">Agent voice responses will appear here chunk by chunk.</div>",
      "  <div class=\"toolbar\">",
      "    <div class=\"group\">",
      "      <label class=\"group-label\" for=\"voiceSelect\">Voice:</label>",
      "      <select id=\"voiceSelect\" title=\"Select auto-detect or lock any neural voice\" aria-label=\"Voice selection\"></select>",
      "    </div>",
      "    <div class=\"group\" role=\"group\" aria-label=\"Playback speed\">",
      "      <span class=\"group-label\">Speed:</span>",
      "      <button class=\"chip\" data-rate=\"-10%\" aria-pressed=\"false\">0.9x</button>",
      "      <button class=\"chip\" data-rate=\"+0%\" aria-pressed=\"false\">1x</button>",
      "      <button class=\"chip\" data-rate=\"+10%\" aria-pressed=\"false\">1.1x</button>",
      "      <button class=\"chip\" data-rate=\"+25%\" aria-pressed=\"false\">1.25x</button>",
      "    </div>",
      "    <div class=\"group\" role=\"group\" aria-label=\"Panel scale and layout\">",
      "      <span class=\"group-label\">Scale:</span>",
      "      <button class=\"chip\" data-scale=\"S\" aria-pressed=\"false\">S</button>",
      "      <button class=\"chip\" data-scale=\"M\" aria-pressed=\"false\">M</button>",
      "      <button class=\"chip\" data-scale=\"L\" aria-pressed=\"false\">L</button>",
      "      <button class=\"chip\" data-scale=\"XL\" aria-pressed=\"false\">XL</button>",
      "      <button class=\"chip\" data-flip=\"1\" title=\"Move Status Bar controls between Left and Right\" aria-label=\"Move Status Bar controls between Left and Right\">Bar Left⇄Right</button>",
      "    </div>",
      "  </div>",
      "</div>",
      "<script nonce=\"" + nonce + "\">",
      "const vscode = acquireVsCodeApi();",
      "const SCALES = { S: '0.88', M: '1.02', L: '1.16', XL: '1.36' };",
      "const PLAY_SVG = '<svg aria-hidden=\"true\" viewBox=\"0 0 16 16\"><path d=\"M4 2.5v11l9-5.5-9-5.5z\"/></svg>';",
      "const PAUSE_SVG = '<svg aria-hidden=\"true\" viewBox=\"0 0 16 16\"><path d=\"M3.5 2.5h3.2v11H3.5v-11zm5.8 0h3.2v11H9.3v-11z\"/></svg>';",
      "const ALIASES = " + aliasJson + ";",
      "let currentCatalog = " + initCatalogJson + ";",
      "let lastVoiceOverride = 'auto';",
      "document.getElementById('playIcon').innerHTML = PLAY_SVG;",
      "function shortVoiceName(id) {",
      "  const parts = String(id || '').split('-');",
      "  return (parts[parts.length - 1] || id).replace(/Neural$/, '');",
      "}",
      "function renderVoiceSelect(catalog, selectedValue) {",
      "  const sel = document.getElementById('voiceSelect');",
      "  sel.innerHTML = '';",
      "  const autoOpt = document.createElement('option');",
      "  autoOpt.value = 'auto';",
      "  autoOpt.textContent = 'Auto (Detect 12 Languages)';",
      "  sel.appendChild(autoOpt);",
      "  const known = new Set(['auto']);",
      "  (catalog || []).forEach((item) => {",
      "    const og = document.createElement('optgroup');",
      "    og.label = item.label + ' (' + item.lang.toUpperCase() + ')';",
      "    const entries = [",
      "      { id: item.male || item.default, role: 'Male' },",
      "      { id: item.female, role: 'Female' }",
      "    ];",
      "    entries.forEach((e) => {",
      "      if (!e.id || known.has(e.id)) return;",
      "      known.add(e.id);",
      "      const opt = document.createElement('option');",
      "      opt.value = e.id;",
      "      opt.textContent = item.label + ' — ' + shortVoiceName(e.id) + ' (' + e.role + ')';",
      "      og.appendChild(opt);",
      "    });",
      "    if (og.children.length > 0) sel.appendChild(og);",
      "  });",
      "  const raw = String(selectedValue || 'auto').trim();",
      "  const normalized = ALIASES[raw.toLowerCase()] || raw || 'auto';",
      "  if (normalized && !known.has(normalized)) {",
      "    const custom = document.createElement('option');",
      "    custom.value = normalized;",
      "    custom.textContent = 'Custom: ' + normalized;",
      "    sel.appendChild(custom);",
      "  }",
      "  sel.value = normalized || 'auto';",
      "}",
      "renderVoiceSelect(currentCatalog, 'auto');",
      "document.getElementById('voiceSelect').addEventListener('change', (ev) => {",
      "  vscode.postMessage({ type: 'prefs', voice: ev.target.value });",
      "});",
      "document.addEventListener('click', (ev) => {",
      "  const btn = ev.target.closest('button');",
      "  if (!btn) return;",
      "  if (btn.dataset.cmd) vscode.postMessage({ type: 'cmd', cmd: btn.dataset.cmd });",
      "  else if (btn.dataset.scale) vscode.postMessage({ type: 'scale', scale: btn.dataset.scale });",
      "  else if (btn.dataset.rate) vscode.postMessage({ type: 'prefs', rate: btn.dataset.rate });",
      "  else if (btn.dataset.flip) vscode.postMessage({ type: 'flipStatusBar' });",
      "  else if (btn.dataset.guide) vscode.postMessage({ type: 'openInstallGuide' });",
      "});",
      "window.addEventListener('message', (event) => {",
      "  const msg = event.data;",
      "  if (!msg) return;",
      "  if (msg.type === 'voices' && Array.isArray(msg.data)) {",
      "    currentCatalog = msg.data;",
      "    renderVoiceSelect(currentCatalog, lastVoiceOverride);",
      "    return;",
      "  }",
      "  if (msg.type !== 'state') return;",
      "  const d = msg.data;",
      "  const scaleKey = d.scale || 'L';",
      "  document.documentElement.style.setProperty('--scale', SCALES[scaleKey] || '1.16');",
      "  const badge = document.getElementById('statusBadge');",
      "  badge.className = 'badge ' + (d.status === 'playing' ? 'playing' : (d.status === 'paused' ? 'paused' : ''));",
      "  badge.textContent = d.status === 'playing' ? 'Playing' : (d.status === 'paused' ? 'Paused' : 'Ready');",
      "  const metaParts = [];",
      "  if (d.lang && d.lang !== '-') metaParts.push(String(d.lang).toUpperCase());",
      "  if (d.voice && d.voice !== '-' && d.voice !== 'auto') metaParts.push(shortVoiceName(d.voice));",
      "  document.getElementById('metaInfo').textContent = metaParts.join(' · ');",
      "  document.getElementById('chunkLabel').textContent = 'Chunk ' + d.chunk + ' / ' + d.total_chunks;",
      "  const pct = d.total_chunks > 0 ? Math.round((d.chunk / d.total_chunks) * 100) : 0;",
      "  document.getElementById('progressFill').style.width = pct + '%';",
      "  document.getElementById('progressBar').setAttribute('aria-valuenow', String(pct));",
      "  const isPlaying = d.status === 'playing';",
      "  const playBtn = document.getElementById('playBtn');",
      "  const playText = isPlaying ? 'Pause' : (d.status === 'paused' ? 'Resume' : 'Play');",
      "  document.getElementById('playIcon').innerHTML = isPlaying ? PAUSE_SVG : PLAY_SVG;",
      "  document.getElementById('playLabel').textContent = playText;",
      "  playBtn.setAttribute('aria-label', playText);",
      "  playBtn.setAttribute('aria-pressed', isPlaying ? 'true' : 'false');",
      "  if (d.current_text) {",
      "    document.getElementById('chunkText').textContent = d.current_text;",
      "  } else if (d.total_chunks === 0) {",
      "    document.getElementById('chunkText').textContent = 'Agent voice responses will appear here chunk by chunk.';",
      "  }",
      "  const coreAlert = document.getElementById('coreAlert');",
      "  const coreAlertText = document.getElementById('coreAlertText');",
      "  if (d.workspace_untrusted) {",
      "    coreAlertText.textContent = 'Restricted Mode: Trust this workspace to allow launching the local Sayback CLI.';",
      "    coreAlert.classList.add('visible');",
      "  } else if (d.core_installed === false) {",
      "    coreAlertText.textContent = 'Sayback core CLI not found. Install it with: pipx install sayback';",
      "    coreAlert.classList.add('visible');",
      "  } else {",
      "    coreAlert.classList.remove('visible');",
      "  }",
      "  const errAlert = document.getElementById('errorAlert');",
      "  const errText = document.getElementById('errorAlertText');",
      "  if (d.last_error) {",
      "    errText.textContent = 'Audio / TTS notice: ' + d.last_error + ' (Run \"sayback doctor --live\" for diagnostics.)';",
      "    errAlert.classList.add('visible');",
      "  } else {",
      "    errAlert.classList.remove('visible');",
      "  }",
      "  document.querySelectorAll('[data-scale]').forEach((el) => {",
      "    const active = el.dataset.scale === scaleKey;",
      "    el.classList.toggle('active-chip', active);",
      "    el.setAttribute('aria-pressed', active ? 'true' : 'false');",
      "  });",
      "  document.querySelectorAll('[data-rate]').forEach((el) => {",
      "    const active = el.dataset.rate === d.rate;",
      "    el.classList.toggle('active-chip', active);",
      "    el.setAttribute('aria-pressed', active ? 'true' : 'false');",
      "  });",
      "  const vKey = (d.voice_override && d.voice_override !== 'auto') ? d.voice_override : 'auto';",
      "  if (vKey !== lastVoiceOverride) {",
      "    lastVoiceOverride = vKey;",
      "    renderVoiceSelect(currentCatalog, vKey);",
      "  }",
      "});",
      "vscode.postMessage({ type: 'ready' });",
      "</script>",
      "</body>",
      "</html>"
    ].join("\n");
  }
}

function activate(context) {
  let statusItems = [];
  let lastSnapshotJson = "";
  let cachedVoiceCatalog = DEFAULT_VOICE_CATALOG;
  let sessionEngaged = false;
  let coreInstalled = resolveSaybackBin().found;

  function refreshCoreCatalog() {
    coreInstalled = resolveSaybackBin().found;
    if (!vscode.workspace.isTrusted || !coreInstalled) {
      refreshUi(true);
      return;
    }
    fetchDynamicVoiceCatalog().then((res) => {
      cachedVoiceCatalog = res.catalog;
      if (res.cliReachable) {
        coreInstalled = true;
      }
      provider.postVoices(cachedVoiceCatalog);
      refreshUi(true);
    });
  }

  const provider = new SaybackViewProvider(async (msg) => {
    if (msg.type === "ready") {
      provider.postVoices(cachedVoiceCatalog);
      refreshUi(true);
      return;
    }
    if (msg.type === "openInstallGuide") {
      vscode.env.openExternal(vscode.Uri.parse(INSTALL_GUIDE_URL));
      return;
    }
    if (msg.type === "cmd") {
      sessionEngaged = msg.cmd !== "stop";
      await dispatchSayback({ cmd: msg.cmd }, [msg.cmd]);
      setTimeout(() => refreshUi(true), 80);
    } else if (msg.type === "prefs") {
      const payload = { cmd: "set_prefs" };
      const args = ["prefs"];
      if (msg.rate) {
        payload.rate = msg.rate;
        args.push("--rate", msg.rate);
      }
      if (msg.voice) {
        payload.voice = msg.voice;
        args.push("--voice", msg.voice);
      }
      await dispatchSayback(payload, args);
      setTimeout(() => refreshUi(true), 90);
    } else if (msg.type === "scale") {
      await vscode.workspace.getConfiguration("sayback").update("uiScale", msg.scale, vscode.ConfigurationTarget.Global);
      refreshUi(true);
    } else if (msg.type === "flipStatusBar") {
      await vscode.commands.executeCommand("sayback.flipStatusBar");
    }
  });

  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider("sayback.playerView", provider)
  );

  function rebuildStatusBar() {
    for (const it of statusItems) {
      it.dispose();
    }
    statusItems = [];
    const sideCfg = vscode.workspace.getConfiguration("sayback").get("statusBarSide");
    const side = sideCfg === "left"
      ? vscode.StatusBarAlignment.Left
      : vscode.StatusBarAlignment.Right;
    const basePrio = side === vscode.StatusBarAlignment.Left ? 95 : 950;
    const step = -1;

    const defs = [
      { key: "label", text: "$(unmute) Sayback", tip: "Open Sayback Player panel", aria: "Open Sayback Player panel", cmd: "sayback.openPanel" },
      { key: "prev", text: "$(chevron-left) Prev", tip: "Sayback: Previous chunk", aria: "Sayback previous chunk", cmd: "sayback.prev" },
      { key: "toggle", text: "$(play) Play", tip: "Sayback: Play / Pause", aria: "Sayback play or pause", cmd: "sayback.toggle" },
      { key: "next", text: "Next $(chevron-right)", tip: "Sayback: Next chunk", aria: "Sayback next chunk", cmd: "sayback.next" },
      { key: "replay", text: "$(debug-restart) Replay", tip: "Sayback: Replay message from start", aria: "Sayback replay message from start", cmd: "sayback.replay" },
      { key: "stop", text: "$(debug-stop) Stop", tip: "Sayback: Stop playback", aria: "Sayback stop playback", cmd: "sayback.stop" }
    ];

    defs.forEach((d, i) => {
      const item = vscode.window.createStatusBarItem(side, basePrio + i * step);
      item.text = d.text;
      item.tooltip = d.tip;
      item.command = d.cmd;
      item.accessibilityInformation = { label: d.aria, role: "button" };
      item._saybackKey = d.key;
      statusItems.push(item);
      context.subscriptions.push(item);
    });
  }

  function refreshUi(force) {
    const st = readDiskState();
    const cfg = vscode.workspace.getConfiguration("sayback");
    st.scale = cfg.get("uiScale") || "L";
    st.core_installed = coreInstalled || st.daemonAlive;
    st.workspace_untrusted = !vscode.workspace.isTrusted;

    const snap = JSON.stringify(st);
    if (!force && snap === lastSnapshotJson) {
      return;
    }
    lastSnapshotJson = snap;

    if (st.status === "playing") {
      sessionEngaged = true;
    } else if (st.status === "idle" || st.status === "stopped" || st.total_chunks === 0) {
      sessionEngaged = false;
    }
    const isActive = st.status === "playing" || (st.status === "paused" && sessionEngaged);
    const counter = st.total_chunks > 0 ? (st.chunk + "/" + st.total_chunks) : "";

    for (const item of statusItems) {
      if (item._saybackKey === "label") {
        if (!st.core_installed) {
          item.text = "$(warning) Sayback";
          item.tooltip = "Sayback core CLI not found — click to open install instructions";
          item.accessibilityInformation = { label: "Sayback core CLI not installed. Open panel.", role: "button" };
        } else if (st.last_error) {
          item.text = "$(warning) Sayback";
          item.tooltip = "Sayback notice: " + st.last_error;
          item.accessibilityInformation = { label: "Sayback warning: " + st.last_error, role: "button" };
        } else {
          item.text = "$(unmute) Sayback";
          if (st.current_text && isActive) {
            item.tooltip = "Sayback (" + counter + "): " + st.current_text;
          } else if (st.status === "paused" && st.total_chunks > 0) {
            item.tooltip = "Open Sayback Player (saved at " + counter + " — click Resume inside panel)";
          } else if (st.total_chunks > 0) {
            item.tooltip = "Open Sayback Player (last message: " + st.total_chunks + " chunks)";
          } else {
            item.tooltip = "Open Sayback Player panel";
          }
          item.accessibilityInformation = { label: "Open Sayback Player panel", role: "button" };
        }
        item.show();
      } else if (!isActive) {
        item.hide();
      } else if (item._saybackKey === "toggle") {
        if (st.status === "playing") {
          item.text = "$(debug-pause) Pause" + (counter ? " " + counter : "");
          item.backgroundColor = new vscode.ThemeColor("statusBarItem.warningBackground");
          item.accessibilityInformation = { label: "Pause Sayback playback" + (counter ? ", chunk " + counter : ""), role: "button" };
        } else {
          item.text = "$(play) Resume" + (counter ? " " + counter : "");
          item.backgroundColor = new vscode.ThemeColor("statusBarItem.prominentBackground");
          item.accessibilityInformation = { label: "Resume Sayback playback" + (counter ? ", chunk " + counter : ""), role: "button" };
        }
        item.show();
      } else {
        item.show();
      }
    }

    provider.postState(st);
  }

  rebuildStatusBar();
  refreshCoreCatalog();

  const registerCmd = (id, fn) => context.subscriptions.push(vscode.commands.registerCommand(id, fn));
  registerCmd("sayback.openPanel", async () => {
    try {
      await vscode.commands.executeCommand("sayback.playerView.focus");
    } catch (_) {
      await vscode.commands.executeCommand("workbench.view.extension.sayback-container");
    }
    refreshUi(true);
  });
  registerCmd("sayback.toggle", async () => {
    sessionEngaged = true;
    await dispatchSayback({ cmd: "toggle" }, ["toggle"]);
    setTimeout(() => refreshUi(true), 70);
  });
  registerCmd("sayback.prev", async () => {
    sessionEngaged = true;
    await dispatchSayback({ cmd: "prev" }, ["prev"]);
    setTimeout(() => refreshUi(true), 70);
  });
  registerCmd("sayback.next", async () => {
    sessionEngaged = true;
    await dispatchSayback({ cmd: "next" }, ["next"]);
    setTimeout(() => refreshUi(true), 70);
  });
  registerCmd("sayback.replay", async () => {
    sessionEngaged = true;
    await dispatchSayback({ cmd: "replay" }, ["replay"]);
    setTimeout(() => refreshUi(true), 70);
  });
  registerCmd("sayback.stop", async () => {
    sessionEngaged = false;
    await dispatchSayback({ cmd: "stop" }, ["stop"]);
    setTimeout(() => refreshUi(true), 70);
  });
  registerCmd("sayback.flipStatusBar", async () => {
    const cfg = vscode.workspace.getConfiguration("sayback");
    const nextSide = cfg.get("statusBarSide") === "left" ? "right" : "left";
    await cfg.update("statusBarSide", nextSide, vscode.ConfigurationTarget.Global);
    rebuildStatusBar();
    refreshUi(true);
  });

  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("sayback.statusBarSide")) {
        rebuildStatusBar();
      }
      if (e.affectsConfiguration("sayback.executablePath")) {
        refreshCoreCatalog();
      } else if (e.affectsConfiguration("sayback")) {
        refreshUi(true);
      }
    })
  );

  if (typeof vscode.workspace.onDidGrantWorkspaceTrust === "function") {
    context.subscriptions.push(
      vscode.workspace.onDidGrantWorkspaceTrust(() => {
        refreshCoreCatalog();
      })
    );
  }

  // Lightweight stat check every 450ms (zero subprocess spawning, ~0% CPU)
  const timer = setInterval(() => refreshUi(false), 450);
  context.subscriptions.push({ dispose: () => clearInterval(timer) });
}

function deactivate() {}

module.exports = { activate, deactivate };
