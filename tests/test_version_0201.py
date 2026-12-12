"""Core 0.21.0 is the version and the health check. 0.20.12 stays in the changelog."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from test_x402 import _load_app

_ROOT = Path(__file__).resolve().parents[1]


def test_t_5_5_1_version_matches_health_and_changelog(tmp_path) -> None:
    module = _load_app(tmp_path)
    assert module.config.APP_VERSION == "0.21.2"
    changelog = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [0.20.12]" in changelog
    assert "## [0.20.7]" in changelog
    assert "## [0.20.6]" in changelog
    assert "## [0.20.5]" in changelog
    assert "## [0.20.4]" in changelog
    assert "## [0.20.3]" in changelog
    assert changelog.index("## [0.21.2]") < changelog.index("## [0.21.1]") < changelog.index("## [0.21.0]") < changelog.index("## [0.20.12]")
    assert changelog.index("## [0.20.12]") < changelog.index("## [0.20.7]")
    assert changelog.index("## [0.20.7]") < changelog.index("## [0.20.6]")
    assert changelog.index("## [0.20.6]") < changelog.index("## [0.20.5]") < changelog.index("## [0.20.4]")
    assert changelog.index("## [0.20.4]") < changelog.index("## [0.20.3]")
    assert "## [0.20.2]" in changelog
    assert "## [0.20.1]" in changelog
    heading = re.search(r"^## \[0\.20\.8\] - (\S+)$", changelog, re.M)
    assert heading is not None
    # The maintainer replaces the placeholder with the deploy date. Both are valid.
    if heading.group(1) != "YYYY-MM-DD":
        date.fromisoformat(heading.group(1))
    previous = re.search(r"^## \[0\.20\.7\] - (\S+)$", changelog, re.M)
    assert previous is not None
    assert previous.group(1) != "YYYY-MM-DD"
    date.fromisoformat(previous.group(1))
    with TestClient(module.app) as http:
        health = http.get("/health")
        assert health.status_code == 200
        assert health.json() == {"ok": True, "version": "0.21.2"}
        assert module.app.openapi()["info"]["version"] == "0.21.2"
    gate = (_ROOT / "gate" / "src" / "satsgate_gate" / "__init__.py").read_text(encoding="utf-8")
    assert '__version__ = "0.15.7"' in gate


def test_t_5_5_2_env_files_do_not_name_the_removed_vendor() -> None:
    for name in (".env.example", "docker-compose.yml"):
        text = (_ROOT / name).read_text(encoding="utf-8")
        assert "COINGECKO" not in text


def test_t_5_5_3_model_b_floor_math_is_unchanged() -> None:
    from app.pricing import floor_msat_at_rate, item_msat_from_usd, sats_ceil_from_usd

    den = 10**8
    assert item_msat_from_usd(10_000, 80_070 * den, den) == 12_489
    assert floor_msat_at_rate(80_070 * den, den) == 1_248
    assert sats_ceil_from_usd(1_000_000, 80_070 * den, den) == 1_249
