"""How this CLI was started, and the same commands spelled that way in everything it prints.

A seller who ran `uvx satsgate init` copies `uvx satsgate ...`; one who ran `python -m satsgate init` (pip, for
example Python from the Microsoft Store, where satsgate is not on PATH) copies `python -m satsgate ...`. The texts
are written once with `satsgate <command>` and rewritten at the output, so no line mixes the two ways.

The style is set by the console entry (`satsgate` and `python -m satsgate`). Called as a library (or from tests)
it is None and every text is printed exactly as written.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO

STYLES = ("uvx", "module", "script")

_SUBCOMMANDS = (
    "init|try|topup|status|price|referral|help|update|email|site|menu|project|account|usdc|"
    "machines|redetect|rename|service-url"
)
# "satsgate init", "uvx satsgate init", "python -m satsgate init". Not "pip install satsgate", satsgate.org, a path,
# or the "python -m satsgate init" that follows "pip install satsgate &&" (that pair is spelled out on purpose).
_CLI_RE = re.compile(r"(?<![\w./@-])(?<!-m )(?<!&& )(?:uvx |python3? -m |py -m )?satsgate(?= (?:" + _SUBCOMMANDS + r")\b)")
_PROXY_RE = re.compile(
    r"(?<![\w./@-])(?<!-m )(?<!&& )(?:uvx (?:--env-file \.env )?)?satsgate-proxy(?= --(?:config|help|version)\b)"
)
_PROXY_MODULE_RE = re.compile(r"(?<![\w./@-])(?<!&& )(?:python3?|py) -m satsgate_proxy(?= --)")
_MODULE_RE = re.compile(r"(?<![\w./@-])(?:python3?|py) -m ")

_style: str | None = None
_python_override: str | None = None


def python_bin(
    *,
    which: Callable[[str], str | None] | None = None,
    os_name: str | None = None,
) -> str:
    """python when it exists; otherwise python3, or py on Windows."""
    if _python_override:
        return _python_override
    which = shutil.which if which is None else which
    os_name = os.name if os_name is None else os_name
    if which("python"):
        return "python"
    if which("python3"):
        return "python3"
    if os_name == "nt" and which("py"):
        return "py"
    return "python3" if os_name != "nt" else "py"


def set_python_bin(value: str | None) -> None:
    global _python_override
    _python_override = value
    _refresh_maps()


def module_prefix(python: str | None = None) -> str:
    return f"{python or python_bin()} -m"


def _cli_map(python: str | None = None) -> dict[str, str]:
    prefix = module_prefix(python)
    return {"uvx": "uvx satsgate", "module": f"{prefix} satsgate", "script": "satsgate"}


def _proxy_map(python: str | None = None) -> dict[str, str]:
    prefix = module_prefix(python)
    return {"uvx": "uvx satsgate-proxy", "module": f"{prefix} satsgate_proxy", "script": "satsgate-proxy"}


# Historical names kept for tests that read the dicts. Values follow this machine's python.
CLI = _cli_map()
PROXY = _proxy_map()


def _refresh_maps() -> None:
    CLI.clear()
    CLI.update(_cli_map())
    PROXY.clear()
    PROXY.update(_proxy_map())


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def detect(
    *,
    argv0: str | None = None,
    orig_argv: Sequence[str] | None = None,
    prefix: str | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str:
    """uvx, module (python -m satsgate) or script (satsgate on PATH). A satsgate script that is not on PATH: module."""
    argv0 = sys.argv[0] if argv0 is None else argv0
    orig = list(getattr(sys, "orig_argv", []) if orig_argv is None else orig_argv)
    prefix = sys.prefix if prefix is None else prefix
    environ = os.environ if environ is None else environ
    which = shutil.which if which is None else which
    for index, item in enumerate(orig[:-1]):
        if item == "-m" and orig[index + 1] == "satsgate":
            return "module"
    name = Path(argv0).name.lower()
    if name == "__main__.py":
        return "module"
    if "archive-v0" in Path(prefix).parts:
        return "uvx"  # uvx runs the tool from an ephemeral environment in its cache
    found = which("satsgate")
    on_path = bool(found) and _same_file(found, argv0) if argv0 else False
    if environ.get("UV") and not on_path:
        return "uvx"
    if on_path:
        return "script"
    return "module"


def set_style(style: str | None) -> None:
    global _style
    if style is not None and style not in STYLES:
        raise ValueError(f"unknown invocation style {style!r}")
    _style = style
    _refresh_maps()


def style() -> str | None:
    return _style


def cli(style_: str | None = None, *, python: str | None = None) -> str:
    """The command that starts this CLI. Without a style: uvx satsgate (the documented default)."""
    return _cli_map(python)[style_ or _style or "uvx"]


def proxy(style_: str | None = None, *, python: str | None = None) -> str:
    return _proxy_map(python)[style_ or _style or "uvx"]


def cli_for_machine(
    invocation_style: str | None,
    python_command: str | None,
    *,
    fallback_both: bool = False,
) -> str | list[str]:
    """Prefix for a command that will run on the named machine."""
    if not invocation_style:
        if fallback_both:
            py = python_command or "python"
            return ["uvx satsgate", f"{py} -m satsgate"]
        return cli()
    return cli(invocation_style, python=python_command or python_bin())


def proxy_for_machine(
    invocation_style: str | None,
    python_command: str | None,
    *,
    fallback_both: bool = False,
) -> str | list[str]:
    if not invocation_style:
        if fallback_both:
            py = python_command or "python"
            return ["uvx satsgate-proxy", f"{py} -m satsgate_proxy"]
        return proxy()
    return proxy(invocation_style, python=python_command or python_bin())


def rewrite_python(text: str, python: str | None = None) -> str:
    chosen = python or python_bin()
    if chosen == "python":
        return text
    return _MODULE_RE.sub(f"{chosen} -m ", text)


def localize(text: str, style_: str | None = None) -> str:
    """Every satsgate and satsgate-proxy command in text, spelled the way this CLI was started."""
    chosen = style_ or _style
    if chosen is None or "satsgate" not in text:
        return rewrite_python(text) if chosen is not None else text
    maps_cli = _cli_map()
    maps_proxy = _proxy_map()
    text = _CLI_RE.sub(maps_cli[chosen], text)
    text = _PROXY_RE.sub(maps_proxy[chosen], text)
    text = _PROXY_MODULE_RE.sub(maps_proxy[chosen], text)
    return rewrite_python(text)


class _Localized:
    """A text stream that localizes each write. Everything else (isatty, flush, fileno) is the wrapped stream's."""

    def __init__(self, stream: TextIO, style_: str) -> None:
        self._stream = stream
        self._style = style_

    def write(self, text: str) -> int:
        self._stream.write(localize(text, self._style))
        return len(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def wrap(stream: TextIO) -> TextIO:
    """The stream itself when no style is set (library use, tests); else a localizing view of it."""
    if _style is None or isinstance(stream, _Localized):
        return stream
    return _Localized(stream, _style)  # type: ignore[return-value]
