"""Paths for the global account created by CLI tests."""

from __future__ import annotations

from pathlib import Path


def account_env() -> Path:
    return Path.home() / ".satsgate" / "account.env"


def account_key() -> str:
    for line in account_env().read_text(encoding="utf-8").splitlines():
        if line.startswith("SATSGATE_ACCOUNT_KEY="):
            return line.split("=", 1)[1].strip()
    raise AssertionError("SATSGATE_ACCOUNT_KEY missing")


def save_account(key: str, root: Path | None = None) -> Path:
    folder = Path.home() / ".satsgate"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "account.env"
    path.write_text(f"SATSGATE_ACCOUNT_KEY={key}\n", encoding="utf-8")
    if root is not None:
        project = root / ".satsgate"
        project.mkdir(parents=True, exist_ok=True)
        (project / "project.json").write_text(
            '{"name": "my-project", "id": 1, "account_fingerprint": "", "modes": ["proxy"]}\n',
            encoding="utf-8",
        )
    return path
