"""PR 3: the human terminal look, and that pipes, NO_COLOR and --json stay plain."""

from __future__ import annotations

import os
import pty
import re
import sys
import termios
import threading
from pathlib import Path

import pytest

from init_harness import ADDRESS, Bound, Scripted, options
from test_init_catalog import SPEC, _openapi
from satsgate import invocation
from satsgate.terms import DECLARATION
from satsgate.ui import Ui, strip_ansi
from try_harness import Core

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="pty.openpty is POSIX")

_TERMS = {
    "SATSGATE_REFERRALS": "1",
    "SATSGATE_TERMS_VERSION": "2026-12-10",
    "SATSGATE_TERMS_GRACE_UNTIL": "2099-01-01",
}
_ANSWERS = ["n\n", "\n", "y\n", "\n", "n\n"]
_TITLES = {"To start charging:", "Optional:"}


def _core(tmp_path: Path) -> Core:
    return Core(tmp_path / "core", terms_env=_TERMS)


def _enable_color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def _run(root: Path, transport, stdout, stderr, **overrides) -> int:
    from satsgate.init import run_init

    stdin = Scripted(list(_ANSWERS), tty=True)
    origin, _seen = _openapi(SPEC)
    return run_init(
        options(
            root,
            json_mode=False,
            mode="proxy",
            kind="api",
            framework="none",
            accept_terms=False,
            usdc="off",
            project=root.name.lower().replace("_", "-")[:32],
            **overrides,
        ),
        transport=Bound(transport, origin),
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
    )


class _Buf:
    def __init__(self) -> None:
        self.parts: list[str] = []

    def write(self, text: str) -> int:
        self.parts.append(text)
        return len(text)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False

    def text(self) -> str:
        return "".join(self.parts)


def _pty_call(fn) -> str:
    master, slave = pty.openpty()
    chunks: list[bytes] = []

    def read() -> None:
        while True:
            try:
                data = os.read(master, 4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    attrs = termios.tcgetattr(slave)
    attrs[1] = attrs[1] & ~termios.ONLCR
    termios.tcsetattr(slave, termios.TCSANOW, attrs)
    stdout = os.fdopen(slave, "w", encoding="utf-8", closefd=True)
    try:
        fn(stdout)
    finally:
        stdout.close()
        thread.join(timeout=2)
        os.close(master)
    return b"".join(chunks).decode("utf-8", errors="replace")


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _rich_blob(text: str) -> str:
    kept: list[str] = []
    for raw in strip_ansi(text).splitlines():
        if re.match(r"^\s*\d+\s+.+\s[─-]{3,}\s*$", raw):
            continue
        if re.match(r"^[╭╰+][─\-].*[╮╯+]$", raw):
            continue
        line = raw
        if line[:1] in {"│", "|"}:
            line = line[1:]
            if line[-1:] in {"│", "|"}:
                line = line[:-1]
        line = line.strip()
        line = re.sub(r"^[✓✗]\s+", "", line)
        line = re.sub(r"^(?:OK|x)\s+", "", line)
        if line:
            kept.append(line)
    return _squash(" ".join(kept))


def _plain_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line in _TITLES:
            continue
        if line.startswith("Share Satsgate:"):
            line = line.split(": ", 1)[1]
        elif line.startswith("Terms: ") and DECLARATION in line:
            line = line[len("Terms: ") :]
        elif line.startswith("Before you start: "):
            line = line[len("Before you start: ") :]
        sentences.append(_squash(line))
    return sentences


def _volatile(text: str) -> str:
    text = re.sub(r"sgp_…\S+", "sgp_…KEY", text)
    text = re.sub(r"sg_…\S+", "sg_…KEY", text)
    text = re.sub(r"sgm_…\S+", "sgm_…KEY", text)
    text = re.sub(r"sgr_…\S+", "sgr_…KEY", text)
    text = re.sub(r"fingerprint [0-9a-f]+", "fingerprint FP", text)
    text = re.sub(r"ref-[0-9A-HJKMNP-TV-Z]+", "ref-CODE", text)
    return text


def test_interactive_account_line_is_under_account_and_payout() -> None:
    from io import StringIO

    from satsgate.init import _Console

    ui = Ui(color=True)
    console = _Console(StringIO(), StringIO(), StringIO(), human=True, ui=ui)
    console.rich_init = True
    console._intro_done = True
    mode = strip_ansi("\n".join(console._stage_rows("How will you charge?\n  1) A proxy")))
    assert "Mode" in mode and "Account & payout" not in mode
    account = strip_ansi("\n".join(console._stage_rows("Account: a free Satsgate account (500 free unlocks a month).")))
    assert "Account & payout" in account
    assert "Mode" not in account


def test_rich_tty_init_has_stages_cards_and_sentence_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    plain_core = _core(tmp_path / "plain-db")
    try:
        plain_out, plain_err = _Buf(), _Buf()
        code = _run(tmp_path / "plain", plain_core.transport, plain_out, plain_err, lightning_address=ADDRESS)
        assert code == 0, plain_out.text() + plain_err.text()
        plain = plain_out.text()
    finally:
        plain_core.close()
    from account_home import account_env

    if account_env().exists():
        account_env().unlink()
    machine_env = account_env().with_name("machine.env")
    if machine_env.exists():
        machine_env.unlink()
    rich_core = _core(tmp_path / "rich-db")
    try:
        def rich(stdout) -> None:
            err = _Buf()
            code_rich = _run(tmp_path / "rich", rich_core.transport, stdout, err, lightning_address=ADDRESS)
            assert code_rich == 0, err.text()

        rendered = _pty_call(rich)
    finally:
        rich_core.close()
    assert "\x1b[" in rendered
    visible = strip_ansi(rendered)
    for label in ("Satsgate", "Terms", "Prices", "To start charging", "Optional", "Share Satsgate", "Account & payout"):
        assert label in visible
    assert "To open the Satsgate Dashboard" in visible or "opens this project's Menu" in visible
    # --mode was a flag, so there is no Mode stage, and the account line is under Account & payout.
    assert not re.search(r"\d+\s+Mode\b", visible)
    assert visible.index("Account & payout") < visible.index("Account:")
    assert re.search(r"\d+\s+Ready", visible)
    lines = visible.splitlines()
    bottom = next(index for index, line in enumerate(lines) if line.startswith("╰"))
    assert lines[bottom + 1] == ""
    assert lines[bottom + 2] != ""
    assert "To open the Satsgate Dashboard, run:" in visible or "opens this project's Menu" in visible
    blob = _rich_blob(_volatile(rendered))
    missing = [
        line
        for line in _plain_sentences(_volatile(plain))
        if line not in blob and not line.startswith("- ") and "satsgate-proxy --config" not in line and "satsgate_proxy --config" not in line
    ]
    assert missing == [], missing[:5]


def test_no_color_on_a_pty_matches_plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    plain_core = _core(tmp_path / "plain-db")
    try:
        plain_out, plain_err = _Buf(), _Buf()
        assert _run(tmp_path / "plain", plain_core.transport, plain_out, plain_err, lightning_address=ADDRESS) == 0, plain_out.text() + plain_err.text()
    finally:
        plain_core.close()
    from account_home import account_env

    if account_env().exists():
        account_env().unlink()
    machine_env = account_env().with_name("machine.env")
    if machine_env.exists():
        machine_env.unlink()
    pty_core = _core(tmp_path / "pty-db")
    try:
        def on_pty(stdout) -> None:
            assert _run(tmp_path / "pty", pty_core.transport, stdout, _Buf(), lightning_address=ADDRESS) == 0, "pty init failed"

        rendered = _pty_call(on_pty)
    finally:
        pty_core.close()
    assert "\x1b[" not in rendered
    assert _volatile(rendered) == _volatile(plain_out.text())


def test_term_dumb_on_a_pty_is_plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    core = _core(tmp_path)
    try:
        def on_pty(stdout) -> None:
            assert _run(tmp_path / "dumb", core.transport, stdout, _Buf()) == 0

        rendered = _pty_call(on_pty)
    finally:
        core.close()
    assert "\x1b[" not in rendered
    assert "To start charging:" in rendered
    assert "Ready." in rendered.splitlines()[-1]


def test_pipe_is_plain_and_json_on_a_pty_has_help_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    core = _core(tmp_path)
    try:
        out, err = _Buf(), _Buf()
        code = _run(tmp_path / "pipe", core.transport, out, err)
        assert code == 0
        assert "\x1b[" not in out.text()
        assert "To start charging:" in out.text()

        def on_pty(stdout) -> None:
            from satsgate.init import run_init

            code_json = run_init(
                options(tmp_path / "json", json_mode=True, mode="proxy", kind="api", framework="none", accept_terms=True, usdc="off"),
                transport=Bound(core.transport),
                stdin=Scripted([], tty=True),
                stdout=stdout,
                stderr=_Buf(),
            )
            assert code_json == 0

        rendered = _pty_call(on_pty)
    finally:
        core.close()
    assert "\x1b[" not in rendered
    import json

    body = json.loads(rendered)
    assert body["help_command"] == "uvx satsgate help --json"
    assert body["exit_code"] == 0


def test_ascii_fallback_and_plain_ui_is_unchanged() -> None:
    plain = Ui()
    assert plain.line("Ready.\nAccount: kept") == ["Ready.", "Account: kept"]
    assert plain.card("Saved", ["Wrote: a"]) == ["Wrote: a"]
    ascii_ui = Ui(color=True, unicode=False)
    card = "\n".join(ascii_ui.card("Saved", ["Wrote: a"]))
    assert "+" in card and "-" in card and "|" in card
    assert "╭" not in card
    ready = "\n".join(ascii_ui.line("Ready."))
    assert "OK" in ready and "✓" not in ready


def test_width_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    sizes = {"columns": 80}

    def terminal_size(fallback=(81, 24)):
        return os.terminal_size((sizes["columns"], 24))

    monkeypatch.setattr("satsgate.ui.shutil.get_terminal_size", terminal_size)
    master, slave = pty.openpty()
    stdout = os.fdopen(slave, "w", encoding="utf-8")
    try:
        sizes["columns"] = 59
        assert Ui.for_streams(stdout, stdout, human=True).rich is False
        sizes["columns"] = 70
        ui = Ui.for_streams(stdout, stdout, human=True)
        assert ui.rich and ui.width == 69
        card = ascii_ui_width = "\n".join(ui.card("Prices", ["one"]))
        assert len(strip_ansi(card.splitlines()[0])) == 69
        sizes["columns"] = 200
        ui = Ui.for_streams(stdout, stdout, human=True)
        assert ui.width == 80
        assert len(strip_ansi("\n".join(ui.card("Prices", ["one"])).splitlines()[0])) == 80
        assert ascii_ui_width
    finally:
        stdout.close()
        os.close(master)


def test_cp1252_stream_uses_ascii_borders(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    monkeypatch.setattr(
        "satsgate.ui.shutil.get_terminal_size",
        lambda fallback=(81, 24): os.terminal_size((100, 24)),
    )
    master, slave = pty.openpty()

    class _Encoded:
        encoding = "cp1252"

        def __init__(self, fd: int) -> None:
            self._fd = fd

        def fileno(self) -> int:
            return self._fd

        def isatty(self) -> bool:
            return True

        def write(self, text: str) -> int:
            text.encode(self.encoding)
            return len(text)

    try:
        stream = _Encoded(slave)
        ui = Ui.for_streams(stream, stream, human=True)
        assert ui.rich and ui.unicode is False
        drawn = "\n".join(ui.card("Saved", ["Ready."]))
        drawn.encode("ascii")
        drawn.encode("cp1252")
        assert "+" in drawn and "╭" not in drawn
    finally:
        os.close(slave)
        os.close(master)


def test_fake_tty_is_plain(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)

    class _Fake:
        def isatty(self) -> bool:
            return True

        def write(self, text: str) -> int:
            return len(text)

    assert Ui.for_streams(_Fake(), _Fake(), human=True).rich is False  # type: ignore[arg-type]


def test_module_style_localizes_before_color(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_color(monkeypatch)
    invocation.set_style("module")
    core = _core(tmp_path)
    try:
        def rich(stdout) -> None:
            assert _run(tmp_path / "mod", core.transport, stdout, _Buf()) == 0

        rendered = _pty_call(rich)
    finally:
        invocation.set_style(None)
        core.close()
    visible = strip_ansi(rendered)
    assert "uvx satsgate" not in visible
    assert "python -m satsgate" in visible
    assert "\x1b[1;36mpython -m satsgate" in rendered
