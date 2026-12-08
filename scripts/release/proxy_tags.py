"""Tags for the public proxy image. ``latest`` is only the highest published proxy-v* tag,
and ``X.Y`` only the highest published patch of that minor."""

from __future__ import annotations

import argparse
import re
import sys

IMAGE = "ghcr.io/mike-io-hash/satsgate-proxy"
_TAG = re.compile(r"^proxy-v(\d+)\.(\d+)\.(\d+)$")
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _version(text: str) -> tuple[int, int, int]:
    matched = _VERSION.fullmatch(text.strip())
    if matched is None:
        raise ValueError(f"unsupported version {text}")
    return int(matched.group(1)), int(matched.group(2)), int(matched.group(3))


def _tags(tags: list[str]) -> list[tuple[int, int, int]]:
    found = []
    for tag in tags:
        matched = _TAG.fullmatch(tag.strip())
        if matched:
            found.append((int(matched.group(1)), int(matched.group(2)), int(matched.group(3))))
    return found


def tag_lines(version: str, existing: list[str], published: list[str] | None = None) -> list[str]:
    """metadata-action ``type=raw`` lines for this proxy version.

    ``X.Y`` moves only when this is the highest patch of that minor, and ``latest`` only
    when this is the highest version. ``published`` lists the proxy-v* tags whose image is
    on GHCR (a tag whose publish failed is not); without it, ``existing`` is used.
    """
    current = _version(version)
    known = [current, *_tags(existing if published is None else published)]
    names = [version]
    if current == max(item for item in known if item[:2] == current[:2]):
        names.append(f"{current[0]}.{current[1]}")
    if current == max(known):
        names.append("latest")
    return [f"type=raw,value={name}" for name in names]


def higher(version: str, tags: list[str]) -> list[str]:
    """The proxy-v* tags above ``version``: the only ones whose image must be checked on GHCR."""
    current = _version(version)
    return [tag.strip() for tag in tags if any(item > current for item in _tags([tag]))]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print GHCR tag definitions for one proxy version.")
    parser.add_argument("version")
    parser.add_argument("tags", nargs="*")
    parser.add_argument(
        "--published",
        nargs="*",
        default=None,
        help="proxy-v* tags whose image is on GHCR. Without it, every tag counts.",
    )
    parser.add_argument("--higher", action="store_true", help="Only print the tags above the version, one per line.")
    args = parser.parse_args(argv)
    try:
        if args.higher:
            lines = higher(args.version, list(args.tags))
        else:
            lines = tag_lines(args.version, list(args.tags), args.published)
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
