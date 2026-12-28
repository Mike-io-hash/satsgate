"""T-RL: the package release train for the proxy, the buyer MCP, and satsgate."""

from __future__ import annotations

import importlib.util
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CURRENT_DOCS = (
    "README.md",
    "CUSTOMER_QUICKSTART.md",
    "docs/api.md",
    "proxy/README.md",
    "mcp/README.md",
    "cli/README.md",
    "gate/README.md",
    "sdk/python/README.md",
)


def _check_tag():
    path = ROOT / "scripts" / "release" / "check_tag.py"
    spec = importlib.util.spec_from_file_location("check_tag_rl", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_tag_rl"] = module
    spec.loader.exec_module(module)
    return module


def test_rl_1_1_release_tags_match_the_tree() -> None:
    check_tag = _check_tag()
    expected = {
        "proxy-v0.22.2": ("satsgate-proxy", "0.22.2"),
        "mcp-v0.15.2": ("satsgate-mcp", "0.15.2"),
        "satsgate-v0.19.3": ("satsgate", "0.19.3"),
        "sdk-v0.12.2": ("satsgate-sdk", "0.12.2"),
    }
    for tag, (dist, version) in expected.items():
        fields = check_tag.evaluate(tag, ROOT)
        assert fields["dist_name"] == dist
        assert fields["version"] == version


def test_rl_1_2_satsgate_pins_the_new_minors() -> None:
    import tomllib

    project = tomllib.loads((ROOT / "cli" / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["dependencies"] == ["satsgate-sdk>=0.12.2,<0.13", "satsgate-proxy>=0.22.2,<0.23", "segno>=1.6.0"]
    assert project["optional-dependencies"]["mcp"] == ["satsgate-mcp>=0.15.2,<0.16"]


def test_rl_1_3_current_docs_do_not_call_released_features_unreleased() -> None:
    for rel in _CURRENT_DOCS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "not in a published release" not in text, rel
        assert "describes the code on the main branch" not in text, rel


def test_rl_1_4_changelog_promotes_the_unreleased_entry() -> None:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    unreleased = text.split("## [Unreleased]\n", 1)[1]
    rest = unreleased.lstrip("\n")
    heading, after = rest.split("\n", 1)
    assert heading.startswith("CLI `satsgate` 0.19.3")
    core_heading = after.split("## [0.23.3] - 2026-12-27\n", 1)[1]
    heading = "## [0.23.3] - 2026-12-27"
    after = core_heading
    core, after = after.split("## [Package release] - 2026-12-27\n", 1)
    assert "account.env" in core
    assert "## [" not in core
    cli, after = after.split("## [0.23.2] - 2026-12-24\n", 1)
    assert "0.19.2" in cli
    assert "## [" not in cli
    previous_core, after = after.split("## [Package release] - 2026-12-24\n", 1)
    assert "GET /" in previous_core
    assert "## [" not in previous_core
    previous_cli, after = after.split("## [Landing page] - 2026-12-24\n", 1)
    assert "0.19.1" in previous_cli
    assert "## [" not in previous_cli
    landing_now, after = after.split("## [0.23.1] - 2026-12-23\n", 1)
    assert "run `init` on the machine where the project runs" in landing_now
    assert "## [" not in landing_now
    previous_core_0231, after = after.split("## [Package release] - 2026-12-23\n", 1)
    assert "wrong-token polls" in previous_core_0231
    assert "## [" not in previous_core_0231
    previous_cli_0190, after = after.split("## [0.23.0] - 2026-12-23\n", 1)
    assert "0.19.0" in previous_cli_0190
    assert "## [" not in previous_cli_0190
    previous_core, after = after.split("## [Package release] - 2026-12-22\n", 1)
    assert "Machines, per-machine keys, installations" in previous_core
    assert "## [" not in previous_core
    current, after = after.split("## [Landing page] - 2026-12-21\n", 1)
    assert "0.18.3" in current and "0.21.5" in current
    assert "## [" not in current
    landing_page, after = after.split("## [Package release] - 2026-12-21\n", 1)
    assert "cd your-project-folder" in landing_page
    assert "No package, API, or database changes." in landing_page
    assert "## [" not in landing_page
    previous_cli, after = after.split("## [Package release] - 2026-12-21\n", 1)
    assert "0.18.2" in previous_cli and "0.21.5" in previous_cli
    assert "## [" not in previous_cli
    previous_cli, after = after.split("## [Package release] - 2026-12-18\n", 1)
    assert "0.18.1" in previous_cli and "0.21.5" in previous_cli
    assert "## [" not in previous_cli
    previous, after = after.split("## [Package release] - 2026-12-18\n", 1)
    assert "0.18.0" in previous and "0.21.5" in previous and "0.22.2" in previous
    assert "## [" not in previous
    previous, after = after.split("## [Package release] - 2026-12-18\n", 1)
    assert "0.17.1" in previous and "0.21.4" in previous and "0.22.1" in previous and "0.18.5" in previous
    assert "## [" not in previous
    cli_section, after = after.split("## [0.22.0] - 2026-12-18\n", 1)
    assert "0.17.0" in cli_section and "satsgate-proxy` 0.21.3" in cli_section
    assert "## [" not in cli_section
    projects_section, after = after.split("## [0.21.3] - 2026-12-17\n", 1)
    assert "Projects under one global account" in projects_section
    assert "## [" not in projects_section
    core_section, after = after.split("## [Package release] - 2026-12-17\n", 1)
    assert "Stricter receipt binding" in core_section and "## [" not in core_section
    package_section, after = after.split("## [0.16.1] - 2026-12-16\n", 1)
    assert "`satsgate-proxy` 0.21.2" in package_section and "`satsgate-sdk` 0.11.3" in package_section
    assert "## [" not in package_section
    sixteen_one, after = after.split("## [0.16.0] - 2026-12-13\n", 1)
    assert "--redetect" in sixteen_one and "## [" not in sixteen_one
    sixteen, after = after.split("## [Docs and landing] - 2026-12-13\n", 1)
    assert "satsgate update" in sixteen and "## [" not in sixteen
    docs_and_landing_update, after = after.split("## [0.15.1] - 2026-12-13\n", 1)
    assert "No package changes" in docs_and_landing_update and "pip install -U satsgate" in docs_and_landing_update
    assert "## [" not in docs_and_landing_update
    _fifteen_one, after = after.split("## [0.15.0] - 2026-12-13\n", 1)
    _fifteen, after = after.split("## [0.14.0] - 2026-12-12\n", 1)
    _pr3, after = after.split("## [0.13.0] - 2026-12-12\n", 1)
    pr2b_cli, after = after.split("## [Package release] - 2026-12-11\n", 1)
    assert "`satsgate` 0.13.0" in pr2b_cli and "`--env-file .env`" in pr2b_cli and "## [" not in pr2b_cli
    pr2a_packages, after = after.split("## [0.21.2] - 2026-12-11\n", 1)
    assert "`satsgate-proxy` 0.21.1" in pr2a_packages and "`satsgate-sdk` 0.11.2" in pr2a_packages
    assert "`satsgate-mcp` 0.15.1" in pr2a_packages and "`satsgate` 0.12.0 is unchanged" in pr2a_packages
    assert "## [" not in pr2a_packages
    pr2a_core, after = after.split("## [Docs and landing] - 2026-12-11\n", 1)
    assert "install_pip" in pr2a_core and "Hosted gate 0.15.7" in pr2a_core and "## [" not in pr2a_core
    docs_and_landing, after = after.split("## [Package release] - 2026-12-11\n", 1)
    assert "No package changes" in docs_and_landing and "https://satsgate.org/llms.txt" in docs_and_landing
    assert "## [" not in docs_and_landing
    new_cli, after = after.split("## [Docs] - 2026-12-11\n", 1)
    assert "`satsgate` 0.12.0" in new_cli and "`satsgate topup`" in new_cli and "## [" not in new_cli
    new_docs, after = after.split("## [Landing] - 2026-12-11\n", 1)
    assert "`llms.txt` and `AGENTS.md`" in new_docs and "## [" not in new_docs
    new_landing, after = after.split("## [Package release] - 2026-12-10\n", 1)
    assert "same fee sentence" in new_landing and "## [" not in new_landing
    new_packages, after = after.split("## [Docs] - 2026-12-10\n", 1)
    assert "`satsgate-proxy` 0.21.0" in new_packages and "`satsgate` 0.11.0" in new_packages
    assert "## [" not in new_packages
    docs, after = after.split("## [Landing] - 2026-12-10\n", 1)
    assert "never more than 10% of the request's price" in docs and "## [" not in docs
    landing, after = after.split("## [0.21.1] - 2026-12-10\n", 1)
    assert "Why Satsgate exists" in landing and "## [" not in landing
    new_core, after = after.split("## [0.21.0] - 2026-12-10\n", 1)
    assert "referred_counts" in new_core and "## [" not in new_core
    core, after = after.split("## [Terms] - 2026-12-10\n", 1)
    assert "Referral program" in core and "powered_by" in core and "## [" not in core
    terms_note, after = after.split("## [Package release] - 2026-12-10\n", 1)
    assert "2026-12-05" in terms_note and "## [" not in terms_note
    proxy_patch, after = after.split("## [Package release] - 2026-12-10\n", 1)
    assert "`satsgate-proxy` 0.20.1" in proxy_patch and "`satsgate` 0.10.1" in proxy_patch
    assert "SATSGATE_PROXY_YAML" in proxy_patch and "## [" not in proxy_patch
    account_patch, after = after.split("## [Package release] - 2026-12-09\n", 1)
    assert "`satsgate` 0.10.1" in account_patch and "`satsgate-proxy` 0.20.0" in account_patch
    assert "## [" not in account_patch
    cloudflare_packages, after = after.split("## [Package release] - 2026-12-09\n", 1)
    assert "`satsgate-proxy` 0.20.0" in cloudflare_packages and "`satsgate` 0.10.0" in cloudflare_packages
    assert "## [" not in cloudflare_packages
    builder_patch, after = after.split("## [Package release] - 2026-12-08\n", 1)
    assert "`satsgate` 0.9.2" in builder_patch and "## [" not in builder_patch
    fly_patch, after = after.split("## [Package release] - 2026-12-08\n", 1)
    assert "`satsgate` 0.9.1" in fly_patch and "## [" not in fly_patch
    fly_packages, after = after.split("## [0.20.12] - 2026-12-07\n", 1)
    assert "`satsgate-proxy` 0.19.0" in fly_packages and "`satsgate` 0.9.0" in fly_packages
    assert "## [" not in fly_packages
    errors_core, after = after.split("## [Package release] - 2026-12-07\n", 1)
    assert "Core 0.20.12" in errors_core and "## [" not in errors_core
    patch_packages, after = after.split("## [Package release] - 2026-12-07\n", 1)
    assert "`satsgate` 0.8.1" in patch_packages and "## [" not in patch_packages
    e2_packages, after = after.split("## [Package release] - 2026-12-07\n", 1)
    assert "`satsgate` 0.8.0" in e2_packages and "## [" not in e2_packages
    e1_packages, after = after.split("## [Package release] - 2026-12-06\n", 1)
    assert "`satsgate` 0.7.0" in e1_packages and "## [" not in e1_packages
    new_packages, after = after.split("## [Package release] - 2026-12-06\n", 1)
    assert "`satsgate-proxy` 0.18.2" in new_packages and "`satsgate` 0.6.0" in new_packages
    assert "## [" not in new_packages
    d2a_packages, after = after.split("## [Package release] - 2026-12-05\n", 1)
    assert "`satsgate-sdk` 0.11.1 and `satsgate-proxy` 0.18.1" in d2a_packages
    assert "pip install -U satsgate-proxy satsgate-sdk" in d2a_packages
    assert "## [" not in d2a_packages
    d1_packages, after = after.split("## [Package release] - 2026-12-05\n", 1)
    assert "`satsgate-proxy` 0.18.0, `satsgate-sdk` 0.11.0, and `satsgate` 0.5.4" in d1_packages
    assert "## [" not in d1_packages
    hotfix_packages, after = after.split("## [Package release] - 2026-12-05\n", 1)
    assert "`satsgate-proxy` 0.17.3" in hotfix_packages
    assert "## [" not in hotfix_packages
    onboarding_packages, after = after.split("## [Package release] - 2026-12-05\n", 1)
    assert "`satsgate` 0.5.3" in onboarding_packages
    assert "`satsgate-proxy` 0.17.2" in onboarding_packages
    assert "`satsgate-sdk` 0.10.3" in onboarding_packages
    assert "## [" not in onboarding_packages
    terms_packages, after = after.split("## [0.20.11] - 2026-12-05\n", 1)
    assert "`satsgate` 0.5.2" in terms_packages
    assert "connect page 0.18.3" in terms_packages
    terms_core, after = after.split("## [Package release] - 2026-12-04\n", 1)
    assert "Core 0.20.11" in terms_core
    region_packages, after = after.split("## [0.20.10] - 2026-12-04\n", 1)
    assert "`satsgate-proxy` 0.17.1" in region_packages
    assert "## [" not in region_packages
    region_core, after = after.split("## [Package release] - 2026-12-04\n", 1)
    assert "Core 0.20.10" in region_core
    assert "## [" not in region_core
    newest_cli, after = after.split("## [0.20.9] - 2026-12-04\n", 1)
    assert "`satsgate` 0.5.1" in newest_cli
    assert "## [" not in newest_cli
    core_new, after = after.split("## [Package release] - 2026-12-04\n", 1)
    assert "Core 0.20.9" in core_new
    assert "## [" not in core_new
    previous_cli, after = after.split("## [Package release] - 2026-11-30\n", 1)
    assert "`satsgate` 0.5.0" in previous_cli
    assert "## [" not in previous_cli
    current, after_current = after.split("## [Package release] - 2026-11-30\n", 1)
    assert "`satsgate-proxy` 0.17.0" in current
    assert "`satsgate-mcp` 0.15.0" in current
    assert "`satsgate` 0.4.0" in current
    assert "## [" not in current
    newest, older = after_current.split("## [Package release] - 2026-11-29\n", 1)
    assert "`satsgate-proxy` 0.16.0 and `satsgate` 0.3.0" in newest
    assert "## [" not in newest
    previous, older = older.split("## [Package release] - 2026-11-29\n", 1)
    assert "`satsgate` 0.2.1" in previous
    assert "`satsgate` 0.2.0" not in previous
    assert "## [" not in previous
    package = older.split("## [0.20.8] - ", 1)
    assert len(package) == 2
    assert "`satsgate` 0.2.0" in package[0]
    assert "## [" not in package[0]
    pending = "## [0.20.8] - " + package[1]
    pending_date = re.fullmatch(r"## \[0\.20\.8\] - (YYYY-MM-DD|\d{4}-\d{2}-\d{2})", pending.split("\n", 1)[0])
    assert pending_date is not None
    if pending_date.group(1) != "YYYY-MM-DD":
        date.fromisoformat(pending_date.group(1))
    body, after_pending = pending.split("## [0.20.7] - ", 1)
    assert "## [" not in body.split("\n", 1)[1]
    released = "## [0.20.7] - " + after_pending
    released_heading = released.split("\n", 1)[0]
    released_date = re.fullmatch(r"## \[0\.20\.7\] - (\d{4}-\d{2}-\d{2})", released_heading)
    assert released_date is not None
    date.fromisoformat(released_date.group(1))
    body, after_pending = released.split("## [0.20.6] - ", 1)
    assert "## [" not in body.split("\n", 1)[1]
    core = "## [0.20.6] - " + after_pending
    core_heading = core.split("\n", 1)[0]
    dated = re.fullmatch(r"## \[0\.20\.6\] - (\d{4}-\d{2}-\d{2})", core_heading)
    assert dated is not None
    date.fromisoformat(dated.group(1))
    rest = core.split("## [0.20.5] - ", 1)
    assert len(rest) == 2
    assert "## [" not in rest[0].split("\n", 1)[1]
    rest = "## [0.20.5] - " + rest[1]
    assert "## [" not in rest.split("\n", 1)[1].split("## [Terms] - 2026-11-27\n", 1)[0]
    after_terms = rest.split("## [Terms] - 2026-11-27\n", 1)[1]
    package_at = after_terms.find("## [Package patch releases] - ")
    assert package_at != -1
    assert "## [" not in after_terms[:package_at]
    entry = unreleased.split("## [0.20.4]", 1)[0]
    assert "not in a published release" not in entry
    assert "`satsgate-proxy` 0.15.1" in entry
    assert "`satsgate-mcp` 0.14.1" in entry
    assert "`satsgate` 0.1.4" in entry
    matched = re.fullmatch(r"## \[(?:Package release|Docs and landing|Docs|Landing page|Landing|\d+\.\d+\.\d+)\] - (\d{4}-\d{2}-\d{2})", heading)
    assert matched is not None, f"set the release date in {heading!r}"
    date.fromisoformat(matched.group(1))
