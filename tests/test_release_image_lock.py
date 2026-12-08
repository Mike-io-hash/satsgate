"""The proxy image installs the pyproject dependencies from a hash lock, and nothing else."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "proxy" / "requirements-image.txt"
SPEC = ROOT / "proxy" / "requirements-image.in"
DOCKERFILE = ROOT / "proxy" / "Dockerfile"
WORKFLOW = ROOT / ".github" / "workflows" / "ghcr.yml"
_NAME = re.compile(r"^([A-Za-z0-9_.-]+)")
_PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\\\s]+)")


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split(".") if part.isdigit())


def _satisfies(version: str, spec: str) -> bool:
    got = _version(version)
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        for op in (">=", "<=", "==", "!=", ">", "<"):
            if part.startswith(op):
                want = _version(part[len(op) :])
                width = max(len(got), len(want))
                left = got + (0,) * (width - len(got))
                right = want + (0,) * (width - len(want))
                ok = {
                    ">=": left >= right,
                    "<=": left <= right,
                    "==": left == right,
                    "!=": left != right,
                    ">": left > right,
                    "<": left < right,
                }[op]
                if not ok:
                    return False
                break
        else:
            raise AssertionError(f"unsupported specifier {part}")
    return True


def _direct() -> dict[str, str]:
    """Name to the version specifier in proxy/pyproject.toml. No tomllib, so Python 3.10 can run it."""
    text = (ROOT / "proxy" / "pyproject.toml").read_text(encoding="utf-8")
    block = text.split("dependencies = [", 1)[1].split("]", 1)[0]
    found: dict[str, str] = {}
    for raw in block.splitlines():
        dep = raw.strip().strip(",").strip().strip('"').strip("'")
        if not dep:
            continue
        matched = _NAME.match(dep)
        assert matched, dep
        found[matched.group(1).lower()] = dep[matched.end() :]
    return found


def _lock_pins() -> dict[str, str]:
    found: dict[str, str] = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        matched = _PIN.match(line.strip())
        if matched:
            found[matched.group(1).lower()] = matched.group(2)
    return found


def test_the_lock_is_the_pyproject_dependencies_and_what_they_need() -> None:
    direct = _direct()
    spec_names = []
    for line in SPEC.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            matched = _NAME.match(text)
            assert matched
            spec_names.append(matched.group(1).lower())
    assert spec_names == list(direct)
    locked = _lock_pins()
    assert set(direct) <= set(locked)
    for name, spec in direct.items():
        assert _satisfies(locked[name], spec), f"{name}=={locked[name]} does not satisfy {spec}"
    # Every locked name is either a direct pin or required by one (the via comment).
    text = LOCK.read_text(encoding="utf-8")
    blocks = re.split(r"\n(?=[A-Za-z])", text)
    for block in blocks:
        matched = _PIN.match(block.strip())
        if not matched:
            continue
        name = matched.group(1).lower()
        assert "--hash=sha256:" in block, name
        if name in direct:
            assert "via -r proxy/requirements-image.in" in block.replace("\n", " ").replace("  ", " ") or "-r proxy/requirements-image.in" in block
        else:
            assert "# via" in block, name


def test_the_dockerfile_installs_the_lock_with_hashes_and_no_deps() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "COPY proxy/requirements-image.txt /build/requirements-image.txt" in text
    assert "pip install --no-cache-dir --require-hashes -r /build/requirements-image.txt" in text
    assert "pip install --no-cache-dir --no-deps /build" in text
    assert "pip check" in text
    assert "pip install --no-cache-dir /build" not in text


def _image_lock():
    import importlib.util

    path = ROOT / "scripts" / "release" / "image_lock.py"
    spec = importlib.util.spec_from_file_location("image_lock", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_freeze_comparison_rejects_a_drifted_image() -> None:
    image_lock = _image_lock()
    lock = LOCK.read_text(encoding="utf-8")
    frozen = "\n".join(f"{name}=={version}" for name, version in _lock_pins().items())
    frozen += "\nsatsgate-proxy==0.19.0\n"
    assert image_lock.compare(lock, frozen) == []
    assert image_lock.compare(lock, frozen.replace("typing-extensions==", "typing_extensions==")) == []
    assert image_lock.compare(lock, frozen.replace("anyio==", "anyio==9."))
    assert any(item.startswith("extra ") for item in image_lock.compare(lock, frozen + "leftpad==1.0\n"))
    missing = "\n".join(line for line in frozen.splitlines() if not line.startswith("anyio=="))
    assert any(item.startswith("missing anyio==") for item in image_lock.compare(lock, missing))


def test_both_image_smokes_check_pip_and_the_freeze() -> None:
    text = re.sub(r'(?m)^on:', '"on":', WORKFLOW.read_text(encoding="utf-8"), count=1)
    loaded = yaml.safe_load(text)
    jobs = loaded["jobs"]
    for name in ("image", "build"):
        runs = [step.get("run") or "" for step in jobs[name]["steps"]]
        smoke = next(item for item in runs if "pip" in item and "image_lock.py --check-freeze" in item)
        assert "pip" in smoke and "check" in smoke
        assert "linux/amd64" in smoke and "linux/arm64" in smoke
