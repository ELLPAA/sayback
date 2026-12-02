from __future__ import annotations

import re

DEFAULT_PRONUNCIATIONS: dict[str, str] = {
    "MCP": "M C P",
    "CLI": "C L I",
    "JSONC": "JSON C",
    "PyPI": "Pie P I",
    "SQLite": "S Q Lite",
}

_KNOWN_FILE_EXTS: frozenset[str] = frozenset(
    {
        "py", "pyi", "js", "jsx", "mjs", "cjs", "ts", "tsx",
        "json", "jsonc", "jsonl", "md", "mdx", "rst", "txt",
        "toml", "yaml", "yml", "ini", "cfg", "conf", "env", "lock",
        "sh", "bash", "zsh", "fish", "ps1", "bat", "cmd",
        "html", "htm", "css", "scss", "less", "svg", "xml",
        "rs", "go", "c", "h", "cpp", "hpp", "cc", "java", "kt",
        "swift", "rb", "php", "lua", "sql", "graphql", "proto",
        "vue", "svelte", "vsix", "whl", "gz", "zip", "tar",
        "log", "csv", "wav", "mp3", "m4a", "ogg", "flac", "pdf",
    }
)

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_FENCE_OPEN_RE = re.compile(r"^\s*([\x60~]{3,})")
_DIFF_START_RE = re.compile(
    r"^(?:diff --git |Index: |--- a/|\+\+\+ b/|@@ -[0-9,]+ \+[0-9,]+ @@)"
)
_DIFF_META_RE = re.compile(
    r"^(?:diff --git |index [0-9a-f]{6,}\.\.|--- |\+\+\+ |@@ |new file mode |deleted file mode |"
    r"old mode |new mode |similarity index |rename from |rename to |\\ No newline)"
)
_TABLE_SEP_RE = re.compile(r"(?m)^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://|mailto:)[^)]+\)")
_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_RAW_URL_RE = re.compile(r"https?://\S+")
_INLINE_CODE_RE = re.compile(r"\x60([^\x60\n]+)\x60")
_HTML_TAG_RE = re.compile(
    r"(?<![A-Za-z0-9_:])</?(?:a|abbr|article|aside|audio|b|blockquote|body|br|button|code|dd|del|"
    r"details|div|dl|dt|em|figcaption|figure|footer|form|h[1-6]|head|header|hr|html|i|iframe|img|"
    r"input|ins|kbd|li|main|mark|nav|ol|p|path|pre|q|s|script|section|small|source|span|strong|"
    r"style|sub|summary|sup|svg|table|tbody|td|th|thead|tr|u|ul|video)\b[^>]{0,120}>",
    re.IGNORECASE,
)
_POSIX_PATH_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9_:/~.\\])"
    r"(~\/|\.\.\/|\.\/|\/)?"
    r"(?:[A-Za-z0-9._-]+\/){1,}"
    r"([A-Za-z0-9._-]*[A-Za-z0-9_])"
)
_WIN_PATH_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9_:/\\])"
    r"([A-Za-z]:\\|\\\\|\.\.\\|\.\\|\\)?"
    r"(?:[A-Za-z0-9._-]+\\){1,}"
    r"([A-Za-z0-9._-]*[A-Za-z0-9_])"
)
_SNAKE_CASE_RE = re.compile(r"(?<=[A-Za-z0-9])_(?=[A-Za-z0-9])")
_DUNDER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])__[A-Za-z][A-Za-z0-9_]*__(?![A-Za-z0-9_])")
_DUNDER_INNER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_HEADING_RE = re.compile(r"(?m)^\s*#{1,6}\s+")
_BLOCKQUOTE_RE = re.compile(r"(?m)^\s*>+\s*")
_BULLET_RE = re.compile(r"(?m)^\s*(?:[-*+•]|\d+[.)])\s+")
_MD_BOLD_AST_RE = re.compile(r"(?<!\*)\*{2,3}(?=\S)(.+?)(?<=\S)\*{2,3}(?!\*)")
_MD_ITALIC_AST_RE = re.compile(r"(?<![\*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\*\w])")
_MD_STRIKE_RE = re.compile(r"(?<!~)~~(?=\S)([^~\n]+?)(?<=\S)~~(?!~)")
_MD_BOLD_UND_RE = re.compile(r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])")
_MD_ITALIC_UND_RE = re.compile(r"(?<![\w])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w])")
_HR_RE = re.compile(r"(?m)^\s*(?:-{3,}|={3,}|\*{3,})\s*$")


def _strip_fenced_blocks(text: str) -> tuple[str, bool]:
    """Remove 3+ backtick/tilde fenced blocks (including 4-backtick and unclosed fences)."""
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    had_code = False

    for line in text.split("\n"):
        if not in_fence:
            m = _FENCE_OPEN_RE.match(line)
            if m:
                marker = m.group(1)
                if len(set(marker)) == 1:
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    had_code = True
                    out.append("")
                    continue
            out.append(line)
        else:
            stripped = line.strip()
            if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                in_fence = False
                fence_char = ""
                fence_len = 0
            continue

    return "\n".join(out), had_code


def _strip_diff_blocks(text: str) -> tuple[str, bool]:
    """Remove unified git diff headers and their +/-/context hunk bodies without touching normal bullets."""
    out: list[str] = []
    in_diff = False
    in_hunk = False
    had_diff = False

    for line in text.split("\n"):
        if _DIFF_START_RE.match(line):
            in_diff = True
            had_diff = True
            if line.startswith("@@ "):
                in_hunk = True
            elif line.startswith("diff --git "):
                in_hunk = False
            continue

        if in_diff:
            if _DIFF_META_RE.match(line):
                if line.startswith("@@ "):
                    in_hunk = True
                continue
            if in_hunk and (line.startswith("+") or line.startswith("-") or line.startswith(" ")):
                continue
            if not line.strip():
                in_diff = False
                in_hunk = False
                out.append("")
                continue
            in_diff = False
            in_hunk = False

        out.append(line)

    return "\n".join(out), had_diff


def _has_known_file_ext(basename: str) -> bool:
    if "." not in basename or basename.startswith("."):
        return False
    ext = basename.rsplit(".", 1)[-1].lower()
    return ext in _KNOWN_FILE_EXTS


def _should_shorten_path(prefix: str, parts: list[str], sep: str) -> bool:
    if len(parts) < 2:
        return False
    if all(p.isdigit() for p in parts):
        return False
    basename = parts[-1]
    has_ext = _has_known_file_ext(basename)

    if prefix:
        if prefix == "/" and len(parts) < 3 and not has_ext:
            return False
        return True

    if len(parts) >= 3 and has_ext and any(not p.isdigit() for p in parts[:-1]):
        return True
    if sep == "\\" and len(parts) >= 2 and has_ext and any(not p.isdigit() for p in parts[:-1]):
        return True
    return False


def _replace_posix_path(match: re.Match[str]) -> str:
    full = match.group(0)
    prefix = match.group(1) or ""
    parts = full[len(prefix) :].split("/")
    if _should_shorten_path(prefix, parts, "/"):
        return parts[-1]
    return full


def _replace_win_path(match: re.Match[str]) -> str:
    full = match.group(0)
    prefix = match.group(1) or ""
    parts = full[len(prefix) :].split("\\")
    if _should_shorten_path(prefix, parts, "\\"):
        return parts[-1]
    return full


def _shorten_paths(text: str) -> str:
    text = _POSIX_PATH_CANDIDATE_RE.sub(_replace_posix_path, text)
    text = _WIN_PATH_CANDIDATE_RE.sub(_replace_win_path, text)
    return text


def _humanize_identifiers(text: str) -> str:
    dunders: list[str] = []

    def _stash_dunder(m: re.Match[str]) -> str:
        idx = len(dunders)
        dunders.append(m.group(0))
        return f"\ue020{idx}\ue021"

    out = _DUNDER_TOKEN_RE.sub(_stash_dunder, text)
    out = _SNAKE_CASE_RE.sub(" ", out)
    for idx, tok in enumerate(dunders):
        out = out.replace(f"\ue020{idx}\ue021", tok)
    return out


def _strip_markdown_emphasis(text: str) -> str:
    s = _MD_BOLD_AST_RE.sub(r"\1", text)
    s = _MD_ITALIC_AST_RE.sub(r"\1", s)
    s = _MD_STRIKE_RE.sub(r"\1", s)
    s = _MD_BOLD_UND_RE.sub(
        lambda m: m.group(0) if _DUNDER_INNER_RE.match(m.group(1)) else m.group(1),
        s,
    )
    s = _MD_ITALIC_UND_RE.sub(r"\1", s)
    return s


def _format_inline_code_token(raw_token: str) -> str:
    token = raw_token.strip()
    if not token:
        return ""
    if len(token) > 80 and (" " in token or ";" in token or "{" in token):
        return " "
    token = _shorten_paths(token)
    token = _humanize_identifiers(token)
    return token


def sanitize_for_speech(
    text: str,
    pronunciations: dict[str, str] | None = None,
) -> str:
    """Strip code blocks, diffs, ANSI noise, raw URLs and markdown syntax while keeping prose natural."""
    if not text:
        return ""

    s = str(text).replace("\r\n", "\n").replace("\r", "\n")
    s = _ANSI_OSC_RE.sub("", s)
    s = _ANSI_CSI_RE.sub("", s)
    s, had_fence = _strip_fenced_blocks(s)
    s, had_diff = _strip_diff_blocks(s)
    s = _TABLE_SEP_RE.sub("", s)
    s = _HR_RE.sub("\n", s)
    s = _MD_IMG_RE.sub(r"\1", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _RAW_URL_RE.sub(" ", s)

    # Stash inline code BEFORE HTML tags and markdown emphasis so generics (`Vec<u8>`),
    # math (`2 * 3`), and identifiers (`__init__`, `*args`, `**kwargs`) are preserved.
    inline_slots: list[str] = []

    def _stash_inline(m: re.Match[str]) -> str:
        formatted = _format_inline_code_token(m.group(1))
        if not formatted.strip():
            return " "
        idx = len(inline_slots)
        inline_slots.append(formatted)
        return f"\ue010{idx}\ue011"

    s = _INLINE_CODE_RE.sub(_stash_inline, s)
    s = _HTML_TAG_RE.sub(" ", s)
    s = _shorten_paths(s)
    s = _HEADING_RE.sub("", s)
    s = _BLOCKQUOTE_RE.sub("", s)
    s = _BULLET_RE.sub("", s)
    s = s.replace("|", ", ")
    s = _strip_markdown_emphasis(s)
    s = _humanize_identifiers(s)

    for idx, slot in enumerate(inline_slots):
        s = s.replace(f"\ue010{idx}\ue011", f" {slot} ")

    lexicon = dict(DEFAULT_PRONUNCIATIONS)
    if pronunciations:
        lexicon.update(pronunciations)
    for word, spoken in lexicon.items():
        if word:
            s = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(word)}(?![A-Za-z0-9_])", spoken, s)

    cleaned_lines: list[str] = []
    for raw_line in s.split("\n"):
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        cleaned_lines.append(line if line else "")

    out = "\n".join(cleaned_lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if not out and (had_fence or had_diff):
        return "Code block omitted."
    return out
