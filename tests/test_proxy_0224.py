"""Proxy 0.22.4: keep public_base with USDC off, and heal x402 without a public URL."""

from __future__ import annotations

from pathlib import Path

import yaml

from satsgate_proxy.config import load_settings
from satsgate_proxy.yaml_render import owned, render_init_yaml


def test_render_keeps_public_base_when_usdc_is_off() -> None:
    text = render_init_yaml(
        kind="api",
        usdc="off",
        rows=[("/weather", 15), ("/**", 20)],
        api_url="http://core.test",
        upstream="http://127.0.0.1:3000",
        public_base="https://api.example.com",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
    )
    assert 'public_base: "https://api.example.com"' in text
    assert "x402" not in text
    empty = render_init_yaml(
        kind="api",
        usdc="off",
        rows=[("/weather", 15), ("/**", 20)],
        api_url="http://core.test",
        upstream="http://127.0.0.1:3000",
        public_base="",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
    )
    assert "public_base" not in empty
    assert 'public_base: ""' not in empty


def test_load_settings_heals_x402_without_public_base(tmp_path: Path) -> None:
    text = render_init_yaml(
        kind="api",
        usdc="live",
        rows=[("/weather", 15), ("/**", 20)],
        api_url="http://core.test",
        upstream="http://127.0.0.1:3000",
        public_base="",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
    )
    # Older CLIs wrote x402 with an empty public_base. Recreate that owned shape.
    broken = text.replace("server:\n  host: 127.0.0.1\n  port: 8080\n", "server:\n  host: 127.0.0.1\n  port: 8080\n  public_base: \"\"\n")
    from satsgate_proxy.yaml_render import add_checksum

    body = "\n".join(line for line in broken.splitlines() if not line.startswith("# init-checksum:")) + "\n"
    owned_text = add_checksum(body)
    path = tmp_path / "satsgate-proxy.yaml"
    path.write_text(owned_text, encoding="utf-8")
    (tmp_path / ".env").write_text("SATSGATE_API_KEY=sgp_test_key_value\nSATSGATE_ORIGIN_SECRET=" + ("a" * 64) + "\n", encoding="utf-8")
    settings = load_settings(path, env_file=tmp_path / ".env")
    healed = path.read_text(encoding="utf-8")
    assert owned(healed)
    assert "x402" not in healed
    assert "public_base" not in healed
    assert settings.public_base == ""
    data = yaml.safe_load(healed)
    assert all(not route.get("x402") for route in data["routes"])
    assert not (tmp_path / ".satsgate").exists()


def test_hand_edited_broken_yaml_is_left_alone(tmp_path: Path) -> None:
    text = render_init_yaml(
        kind="api",
        usdc="live",
        rows=[("/weather", 15), ("/**", 20)],
        api_url="http://core.test",
        upstream="http://127.0.0.1:3000",
        public_base="",
        start="uvx satsgate-proxy --config satsgate-proxy.yaml",
    )
    broken = text.replace(
        "server:\n  host: 127.0.0.1\n  port: 8080\n",
        "server:\n  host: 127.0.0.1\n  port: 8080\n  public_base: \"\"\n",
    ) + "# hand edit\n"
    path = tmp_path / "satsgate-proxy.yaml"
    path.write_text(broken, encoding="utf-8")
    (tmp_path / ".env").write_text("SATSGATE_API_KEY=sgp_test_key_value\nSATSGATE_ORIGIN_SECRET=" + ("a" * 64) + "\n", encoding="utf-8")
    try:
        load_settings(path, env_file=tmp_path / ".env")
    except Exception:
        pass
    assert path.read_text(encoding="utf-8") == broken
    assert not (tmp_path / ".satsgate").exists()
