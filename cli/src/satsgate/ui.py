"""The terminal look of the human output: stage bars, soft cards, colors and glyphs. Standard library only.

Rules that keep it safe:
* Nothing here runs unless the stream is a real terminal (see Ui.for_streams). Tests, pipes, redirects, --json, NO_COLOR,
  TERM=dumb and very narrow windows get exactly the text the CLI printed before: this module returns it unchanged.
* It only adds decoration (color codes, bars, borders, a check mark in front of a result). It never rewrites a sentence.
* It does not import anything from satsgate, so it cannot create an import cycle.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap
from typing import Mapping, Sequence, TextIO

MAX_WIDTH = 80
MIN_WIDTH = 60

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_URL = re.compile(r"https?://[^\s)]+[^\s).,;]")
_VAL = r"[^\s,;)]*[^\s.,;)]"
_VALUE_FLAG_NAMES = (
    r"config|sats|framework|target|mode|price|public-url|lightning-address|upstream|prices-out|kind|ref|site|app-name|project|lightning"
)
_VALUE_FLAGS = rf"(?:--(?:{_VALUE_FLAG_NAMES})(?:=| ){_VAL})"
_COMMAND = re.compile(
    r"(?<![\w./@-])(?:"
    r"(?:(?:uvx |python3? -m |py -m )?satsgate(?:-proxy|_proxy)?|uvx satsgate-proxy|(?:python3?|py) -m satsgate_proxy)"
    r" (?:init|try|topup|status|price|referral|help|update|email|site|menu|project|account|usdc|machines|redetect|rename|service-url|--version|<command>|--config(?:=| )" + _VAL + r")"
    r"(?: (?:rotate-key|list|create|delete|approve|rename|remove))?"
    r"(?: (?:--[\w-]+=[^\s,;)]*[^\s.,;)]|" + _VALUE_FLAGS + r"|--[\w-]+))*"
    r"|(?<=Go to Satsgate Dashboard: )(?:uvx satsgate|python3? -m satsgate|satsgate)(?![\w./-])"
    r"|(?<=Go to Satsgate Dashboard: run )(?:uvx satsgate|python3? -m satsgate|satsgate)(?![\w./-])"
    r"|(?<=To open the Satsgate Dashboard, run: )(?:uvx satsgate|python3? -m satsgate|py -m satsgate|satsgate)(?![\w./-])"
    r"|(?<=To come back later, you only need to run: )(?:uvx satsgate|python3? -m satsgate|py -m satsgate|satsgate)(?![\w./-])"
    r"|(?<=To come back later, open a terminal and run )(?:uvx satsgate|python3? -m satsgate|py -m satsgate|satsgate)(?![\w./-])"
    r"|(?<=From this project folder, )(?:uvx satsgate|python3? -m satsgate|py -m satsgate|satsgate)(?= opens)"
    r"|(?<=\(press )d(?= there for the Satsgate Dashboard\))"
    r"|cd (?:your-project-folder|<your-project-folder>|<project folder>|my-api|~)(?![\w-])"
    r"|cd (?:/[^\s]+|[A-Za-z]:\\[^\s]+)"
    r"|mkdir my-api(?![\w-])"
    r"|(?:python3? -m )?pip install (?:-U )?satsgate(?:-sdk)?(?![\w-])"
    r"|uvx satsgate@latest --version"
    r"|uvx satsgate-proxy@latest --help"
    r"|uvx satsgate-mcp@latest --version"
    r"|uv tool upgrade satsgate(?![\w-])"
    r"|pipx upgrade satsgate(?![\w-])"
    r"|python3? -m uvicorn " + _VAL + rf"(?: --[\w-]+(?:=| ){_VAL})*"
    r"|uvx --from workers-py pywrangler deploy"
    r")"
)
_LABEL = re.compile(r"^([A-Z][A-Za-z ]{1,24}:)(?= )")
_MARKER = re.compile(r"^(\s*)((?:\d+\)|[-*\u2022]) )")
_HINT = re.compile(r"(\[(?:y/N|Y/n|y/n|\d+|Enter|Press Enter[^\]]*)\])")
_NUMBER = re.compile(r"^(\s*)((?:\d+|[a-z])\))(?= )")
_LINK_CODE = re.compile(r"\b[A-Z2-9]{3}-[A-Z2-9]{3}\b")
_ACTION = re.compile(r"\b([a-z]\))")
_BARE_CLI = re.compile(r"^(\s+)((?:uvx satsgate|python3? -m satsgate|py -m satsgate|satsgate))$")
_MENU_ROW = re.compile(r"^(\s+[a-z]\)\s+\S+\s+)")
# A line that starts with one of these is a result: it gets a check mark (or an amber !) in front.
GOOD_PREFIXES = ("Checked:", "Account:", "Found ", "Check OK:", "Terms accepted", "Ready.", "Wallet connected.")
WARN_PREFIXES = ("Action needed:", "Not sold:", "Still sold,", "Not live yet")

_SGR = {"bold": "1", "dim": "2", "cyan": "1;36", "orange": "1;38;5;208", "green": "1;32", "yellow": "1;33", "red": "1;31"}
_PILL = {
    "cyan": "30;106;1",
    "orange": "30;48;5;208;1",
    "green": "30;102;1",
    "yellow": "30;103;1",
    "red": "97;101;1",
}
_USAGE_PHRASE = re.compile(r"\d+ free, \d+ paid this month")
_EXPIRES_PHRASE = re.compile(r"expires in (?:less than 1 min|\d+ min)")
_STORED_CONFIG = re.compile(r"stored config")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def _enable_windows_vt(stream: TextIO) -> bool:
    """Ask the Windows console to read color codes (Windows Terminal already does; the old console must be asked)."""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & 0x0004:  # ENABLE_VIRTUAL_TERMINAL_PROCESSING is already on
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def _real_terminal(stream: TextIO) -> bool:
    """True only for a real console. A test double (isatty but no file descriptor) is not one."""
    try:
        return bool(stream.isatty()) and os.isatty(stream.fileno())
    except Exception:
        return False


def _can_encode(stream: TextIO, text: str) -> bool:
    try:
        text.encode(getattr(stream, "encoding", None) or "ascii")
        return True
    except (UnicodeEncodeError, LookupError):
        return False


class Ui:
    """How one run looks. Build it with for_streams (real use) or Ui(color=True) (tests)."""

    def __init__(self, *, color: bool = False, unicode: bool = True, width: int = MAX_WIDTH, prompt_color: bool | None = None) -> None:
        self.color = color
        self.unicode = unicode
        self.width = max(MIN_WIDTH, min(width, MAX_WIDTH))
        self.prompt_color = color if prompt_color is None else (color and prompt_color)
        self.stages = 0
        if unicode:
            self.tl, self.tr, self.bl, self.br, self.h, self.v = "\u256d", "\u256e", "\u2570", "\u256f", "\u2500", "\u2502"
            self.ok, self.warn, self.bad = "\u2713", "!", "\u2717"
        else:
            self.tl = self.tr = self.bl = self.br = "+"
            self.h, self.v = "-", "|"
            self.ok, self.warn, self.bad = "OK", "!", "x"

    @property
    def rich(self) -> bool:
        return self.color

    @classmethod
    def for_streams(
        cls, stdout: TextIO, stderr: TextIO, *, human: bool, environ: Mapping[str, str] | None = None, windows: bool | None = None
    ) -> "Ui":
        """Rich only for a person at a real terminal that can show it. Everything else: the plain text of today."""
        environ = os.environ if environ is None else environ
        windows = sys.platform == "win32" if windows is None else windows
        if not human or environ.get("NO_COLOR") or environ.get("TERM", "").lower() == "dumb":
            return cls()
        if not _real_terminal(stdout):
            return cls()
        if windows and not _enable_windows_vt(stdout):
            return cls()
        columns = shutil.get_terminal_size((MAX_WIDTH + 1, 24)).columns
        width = min(MAX_WIDTH, columns - 1)
        if width < MIN_WIDTH:
            return cls()
        unicode = _can_encode(stdout, "\u256d\u2500\u2502\u2713\u2717")
        return cls(color=True, unicode=unicode, width=width, prompt_color=_real_terminal(stderr))

    # ---- color -----------------------------------------------------------
    def paint(self, style: str, text: str) -> str:
        return f"\x1b[{_SGR[style]}m{text}\x1b[0m" if self.color and text else text

    def inline(self, text: str, *, accent: str = "cyan") -> str:
        """Bold label, accent-colored commands and URLs. Only color codes are added; the words are the same."""
        if not self.color or not text:
            return text
        lead = ""
        if text.startswith(self.ok + " "):
            lead = self.paint("green", self.ok) + " "
            text = text[len(self.ok) + 1 :]
        elif not self.unicode and text.startswith("OK "):
            lead = self.paint("green", "OK") + " "
            text = text[3:]
        return lead + self._inline_body(text, accent=accent)

    def _inline_body(self, text: str, *, accent: str = "cyan") -> str:
        text = _LABEL.sub(lambda m: self.paint("bold", m.group(1)), text, count=1)
        text = _COMMAND.sub(lambda m: self.paint(accent, m.group(0)), text)
        text = _NUMBER.sub(lambda m: m.group(1) + self.paint(accent, m.group(2)), text, count=1)
        text = _ACTION.sub(lambda m: self.paint(accent, m.group(1)), text)
        text = _LINK_CODE.sub(lambda m: self.paint(accent, m.group(0)), text)
        parts = re.split(r"(\x1b\[[0-9;]*m)", text)
        out: list[str] = []
        inside = False
        for part in parts:  # a URL that is already inside a colored command stays as it is
            if _ANSI.fullmatch(part):
                inside = part != "\x1b[0m"
                out.append(part)
            else:
                out.append(part if inside else _URL.sub(lambda m: self.paint(accent, m.group(0)), part))
        return "".join(out)

    # ---- wrapping --------------------------------------------------------
    @staticmethod
    def _protect(text: str) -> str:
        text = _COMMAND.sub(lambda m: m.group(0).replace(" ", "\u00a0"), text)
        text = _USAGE_PHRASE.sub(lambda m: m.group(0).replace(" ", "\u00a0"), text)
        text = _EXPIRES_PHRASE.sub(lambda m: m.group(0).replace(" ", "\u00a0"), text)
        return _STORED_CONFIG.sub(lambda m: m.group(0).replace(" ", "\u00a0"), text)

    def wrap(self, text: str, width: int, hang: str = "  ") -> list[str]:
        rows = textwrap.wrap(
            self._protect(text),
            width,
            subsequent_indent=hang,
            break_long_words=False,
            break_on_hyphens=False,
            replace_whitespace=False,
        )
        fitted: list[str] = []
        for row in rows or [""]:
            plain = row.replace("\u00a0", " ")
            if len(plain) <= width or ("http://" not in plain and "https://" not in plain):
                fitted.append(plain)
                continue
            start = 0
            first = True
            while start < len(plain):
                limit = width if first else max(width - len(hang), 1)
                chunk = plain[start : start + limit]
                fitted.append(chunk if first else hang + chunk)
                start += limit
                first = False
        return fitted or [""]

    @staticmethod
    def _hang(line: str, default: str = "  ") -> str:
        menu = _MENU_ROW.match(line)
        if menu:
            return " " * len(menu.group(1))
        marker = _MARKER.match(line)
        return " " * (len(marker.group(1)) + len(marker.group(2))) if marker else default

    # ---- building blocks -------------------------------------------------
    def stage(self, title: str, *, tone: str = "cyan") -> list[str]:
        """A numbered bar: ' 2  Account & payout  -----'. [] when the output is plain."""
        if not self.color:
            return []
        self.stages += 1
        label = f" {self.stages}  {title} "
        rule = self.paint("dim", self.h * max(self.width - len(label) - 1, 3))
        return ["", f"\x1b[{_PILL[tone]}m{label}\x1b[0m {rule}"]

    def banner(self, title: str, subtitle: str = "", *, tone: str = "orange") -> list[str]:
        """A full-width pill so Dashboard (orange) and Project Menu (cyan) are obvious at a glance."""
        if not self.color:
            rows = [title]
            if subtitle:
                rows.append(subtitle)
            return rows
        label = f" {title} "
        bar = f"\x1b[{_PILL[tone]}m{label}\x1b[0m " + self.paint(tone, self.h * max(self.width - len(label) - 1, 3))
        rows = [bar]
        if subtitle:
            rows.append(self.paint("dim", subtitle))
        return rows

    def mini_card(self, text: str, *, tone: str = "cyan", accent: str | None = None) -> list[str]:
        """A compact rounded box sized to one line. Plain output is that line, with no color and no box."""
        if accent is None:
            accent = "orange" if tone == "orange" else "cyan"
        if not self.color:
            return [text]

        def paint(piece: str) -> str:
            return self.paint(tone, piece)

        if "\n" in text:
            lines = text.splitlines()
            longest = max((len(strip_ansi(line)) for line in lines), default=0)
            width = min(max(longest + 4, 24), self.width)
            inner = width - 4
            rows = [paint(self.tl + self.h * (width - 2) + self.tr)]
            for line in lines:
                body = self.inline(line, accent=accent)
                pad = max(inner - len(strip_ansi(body)), 0)
                rows.append(paint(self.v) + " " + body + (" " * pad) + " " + paint(self.v))
            rows.append(paint(self.bl + self.h * (width - 2) + self.br))
            return rows

        if len(strip_ansi(text)) > self.width - 4:
            width = self.width
            inner = width - 4
            rows = [paint(self.tl + self.h * (width - 2) + self.tr)]
            for piece in self.wrap(text, inner, "   "):
                body = self.inline(piece, accent=accent)
                pad = max(inner - len(strip_ansi(body)), 0)
                rows.append(paint(self.v) + " " + body + (" " * pad) + " " + paint(self.v))
            rows.append(paint(self.bl + self.h * (width - 2) + self.br))
            return rows
        width = min(max(len(strip_ansi(text)) + 4, 24), self.width)
        inner = width - 4
        body = self.inline(text, accent=accent)
        pad = max(inner - len(strip_ansi(body)), 0)
        return [
            paint(self.tl + self.h * (width - 2) + self.tr),
            paint(self.v) + " " + body + (" " * pad) + " " + paint(self.v),
            paint(self.bl + self.h * (width - 2) + self.br),
        ]

    def card(self, title: str, lines: Sequence[str], *, tone: str = "dim", icon: str = "", accent: str | None = None) -> list[str]:
        """A rounded box with the title in the top border. Long lines wrap inside it; a command is never split."""
        if accent is None:
            accent = "orange" if tone == "orange" else "cyan"
        if not self.color:
            return list(lines)

        def paint(text: str) -> str:
            return self.paint(tone, text)

        inner = self.width - 4
        head = f" {icon + ' ' if icon else ''}{title} " if title else ""
        rows = [paint(self.tl + self.h) + paint(head) + paint(self.h * max(self.width - 3 - len(head), 1) + self.tr)]
        previous = ""
        for raw in lines:
            dashboard_command = previous.rstrip().endswith("SATSGATE DASHBOARD:") and _BARE_CLI.match(raw)
            come_back_command = previous.rstrip() == "To come back later, you only need to run:" and _BARE_CLI.match(raw)
            next_command = previous.rstrip() == "cd ~" and _BARE_CLI.match(raw)
            previous = raw
            for piece in (self.wrap(raw, inner, self._hang(raw, "")) if raw else [""]):
                pad = max(inner - len(strip_ansi(piece)), 0)
                if dashboard_command or come_back_command or next_command:
                    match = _BARE_CLI.match(piece) or _BARE_CLI.match(raw)
                    if match is not None:
                        tone = "orange" if (dashboard_command or come_back_command or next_command or accent == "orange") else accent
                        if next_command:
                            tone = "orange"
                        body = match.group(1) + self.paint(tone, match.group(2))
                    else:
                        body = self.inline(piece, accent=accent)
                else:
                    body = self.inline(piece, accent=accent)
                rows.append(paint(self.v) + " " + body + " " * pad + " " + paint(self.v))
        rows.append(paint(self.bl + self.h * (self.width - 2) + self.br))
        return rows

    def line(self, text: str) -> list[str]:
        """One printed message (it may hold several lines) as the rows to write. Plain output: the text, untouched.

        A line that starts with "✗ " uses the bad glyph (red when there is color). Plain output prints that glyph,
        which is "x " when the stream is ASCII-only.
        """
        if not self.color:
            return [self._plain_bad(row) for row in text.split("\n")]
        rows: list[str] = []
        for raw in text.split("\n"):
            lead = ""
            if raw.startswith(GOOD_PREFIXES):
                lead, hang = self.paint("green", self.ok) + " ", "  "
            elif raw.startswith(WARN_PREFIXES):
                lead, hang = self.paint("yellow", self.warn) + " ", "  "
            elif raw.startswith("\u2717 "):
                lead, hang = self.paint("red", self.bad) + " ", "  "
                raw = raw[2:]
            elif raw.startswith("! "):
                lead, hang = self.paint("yellow", "!") + " ", "  "
                raw = raw[2:]
            elif raw[:2].strip() == "" and raw[:2] != "" and not _MARKER.match(raw):
                rows.append(raw)  # indented and not a list item: a table or code. Never touched.
                continue
            else:
                hang = self._hang(raw)
            indent = 2 if lead else 0  # the glyph and a space; continuation rows line up under the text
            pieces = self.wrap(raw, self.width - indent, hang) if len(raw) + indent > self.width else [raw]
            for index, piece in enumerate(pieces):
                rows.append((lead if index == 0 else " " * indent) + self.inline(piece))
        return rows

    def _plain_bad(self, raw: str) -> str:
        if raw.startswith("\u2717 "):
            return self.bad + " " + raw[2:]
        return raw

    def prompt(self, text: str) -> str:
        """The question as typed to stderr: the [y/N] hint is dim. Same words."""
        if not self.prompt_color:
            return text
        return _HINT.sub(lambda m: self.paint("dim", m.group(1)), text)

    def split_table(self, text: str) -> tuple[list[str], list[str]] | None:
        """The price table the review screen draws: (rows for a card, the lines after it), or None for any other text."""
        rows = text.split("\n")
        if not self.color or len(rows) < 2:
            return None
        numbered = re.match(r"^ +\s*#\s+(Route|Tool) +Price +USDC$", rows[0]) is not None
        plain = re.match(r"^  (Route|Tool) +Price +USDC$", rows[0]) is not None
        if not numbered and not plain:
            return None

        def take(chunk: list[str]) -> list[str]:
            # A numbered row keeps its leading spaces so the number column stays aligned.
            return list(chunk) if numbered else [line[2:] for line in chunk]

        for index, row in enumerate(rows):
            if row.startswith(("  Default free paths:", "  USDC on Base:", "  Type a group number")):
                return take(rows[:index]), [line[2:] for line in rows[index:]]
        return take(rows), []
