#!/usr/bin/env -S uv run python
"""Locate the shared ts_notes tree at the hse_ts_course repository root."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


DEFAULT_REPO = Path("/Users/mzekhov/Projects/hse_ts_course")


class LocateError(RuntimeError):
    """User-facing error for invalid notes discovery state."""


def find_repo(repo: str | Path | None = None) -> Path:
    repo_path = Path(repo).expanduser() if repo else DEFAULT_REPO
    repo_path = repo_path.resolve()
    if not repo_path.exists():
        raise LocateError(f"repository does not exist: {repo_path}")
    if not repo_path.is_dir():
        raise LocateError(f"repository path is not a directory: {repo_path}")
    return repo_path


def locate_ts_notes(repo: str | Path | None = None) -> dict[str, str]:
    repo_path = find_repo(repo)
    ts_notes_dir = repo_path / "ts_notes"
    main_tex = ts_notes_dir / "ts_notes.tex"
    if not main_tex.is_file():
        raise LocateError(f"notes file not found: {main_tex}")

    chapters_dir = ts_notes_dir / "chapters"
    images_dir = chapters_dir / "images"
    images_code_dir = chapters_dir / "images_code"

    return {
        "repo_dir": str(repo_path),
        "ts_notes_dir": str(ts_notes_dir),
        "main_tex": str(main_tex),
        "chapters_dir": str(chapters_dir),
        "images_dir": str(images_dir),
        "images_code_dir": str(images_code_dir),
    }


def _print_text(data: dict[str, str]) -> None:
    for key in (
        "repo_dir",
        "ts_notes_dir",
        "chapters_dir",
        "images_dir",
        "images_code_dir",
    ):
        print(f"{key}={data[key]}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        default=str(DEFAULT_REPO),
        help=f"hse_ts_course repository path (default: {DEFAULT_REPO})",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="output format (default: json)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        data = locate_ts_notes(args.repo)
    except LocateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _print_text(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
