"""Check that every dependency line is a valid PEP 508 requirement."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

try:
    from packaging.requirements import InvalidRequirement, Requirement
except ImportError:  # packaging is vendored by pip in a normal Python install
    from pip._vendor.packaging.requirements import (  # type: ignore[no-redef]
        InvalidRequirement,
        Requirement,
    )


ROOT = Path(__file__).resolve().parent.parent


def _without_comment(raw: str) -> str:
    for index, char in enumerate(raw):
        if char == "#" and (index == 0 or raw[index - 1].isspace()):
            return raw[:index]
    return raw


def _requirements(path: Path, seen: frozenset[Path]) -> Iterator[tuple[Path, int, str]]:
    path = path.resolve()
    if path in seen:
        return
    seen = seen | {path}
    if not path.is_file():
        yield path, 0, "<file not found>"
        return

    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = _without_comment(raw).strip()
        if not line:
            continue
        if line.startswith("-r ") or line.startswith("--requirement "):
            include = line.split(maxsplit=1)[1]
            yield from _requirements(path.parent / include, seen)
            continue
        yield path, number, line


def check(path: Path) -> tuple[list[tuple[int, str, str]], int]:
    problems = []
    checked = 0
    for source, number, line in _requirements(path, frozenset()):
        if number == 0:
            problems.append((number, line, f"included file not found: {source}"))
            continue
        if line.startswith("-"):
            problems.append((number, line, "unsupported pip option"))
            continue
        try:
            Requirement(line)
        except InvalidRequirement as error:
            problems.append((number, line, str(error).splitlines()[0]))
        else:
            checked += 1
    return problems, checked


def main() -> int:
    paths = [ROOT / "requirements.txt"]
    failures = []
    checked = 0
    for path in paths:
        path_problems, path_checked = check(path)
        for number, line, reason in path_problems:
            source = path
            if number == 0 and line.startswith("<file not found>"):
                # The original path or an include is included in the reason.
                reason = line
            failures.append((source, number, line, reason))
        checked += path_checked

    if failures:
        for path, number, line, reason in failures:
            print(
                f"{path.relative_to(ROOT)}:{number}: {reason}: {line}",
                file=sys.stderr,
            )
        return 1
    print(f"OK: {checked} dependency requirement lines parse.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
