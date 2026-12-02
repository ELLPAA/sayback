# Sayback Voice Player (VS Code / Cursor Extension)

Accessible, cross-platform visual controls for [Sayback](https://github.com/ELLPAA/sayback) MCP voice playback.

## Prerequisite

Install the Sayback Python core first:

```bash
pipx install sayback
```

## Features

- **Uncluttered Status Bar (Right by default):** Shows a clean `Sayback` button while idle (and on fresh window launch) and expands wide clickable controls (`Prev`, `Pause/Resume 3/12`, `Next`, `Replay`, `Stop`) while actively playing or paused in the current session.
- **Bottom Panel Player:** Lives alongside Terminal and Output so opening it never closes your AI coding chat or file explorer (drag it anywhere if you prefer).
- **12-Language Dynamic Voice Selector:** Switch between Auto-Detect and any built-in neural voice (`en`, `fa`, `ar`, `tr`, `de`, `fr`, `es`, `ru`, `zh`, `ja`, `ko`, `hi`) with automatic RTL/LTR chunk display (`dir="auto"`).
- **Screen-Reader & Accessibility Support:** Status Bar `accessibilityInformation`, ARIA live regions, progressbar roles, `aria-pressed` states, and `S / M / L / XL` UI scaling.
- **Local UI & Workspace Trust Safe:** Runs as a local UI extension (`extensionKind: ["ui"]`) so audio stays on your local machine over Remote-SSH/WSL, and respects VS Code Workspace Trust before executing the local CLI.
