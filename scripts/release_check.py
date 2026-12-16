"""Check that a release tag matches the code, and print its release notes.

    uv run python scripts/release_check.py v0.1.0 [--notes FILE]

A tag can be released only when:

* it is ``v`` followed by the version in both ``pyproject.toml`` files;
* the software package pins the core at that same version;
* ``CHANGELOG.md`` has a ``## <version>`` heading with at least one line under it.

With ``--notes FILE`` the lines under that heading are written to FILE, for the GitHub
release. Exit codes: 0 the tag can be released, 1 it cannot, with each reason printed.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
_VERSION_ASSIGN = re.compile(r'^__version__\s*=\s*"([^"]+)"\s*$', re.MULTILINE)
REQUIRED_EXTRAS: tuple[str, ...] = (
    "software",
    "evals",
    "postgres",
    "s3",
    "dbos",
    "temporal",
    "web",
    "ofs",
)


def _init_version(path: Path) -> str | None:
    """Read ``__version__ = "..."`` from a package ``__init__.py`` without importing it."""
    if not path.is_file():
        return None
    match = _VERSION_ASSIGN.search(path.read_text(encoding="utf-8"))
    return match.group(1) if match else None


def _project(pyproject: Path) -> dict[str, object]:
    return tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]


def release_notes(changelog: str, version: str) -> str | None:
    """The lines under ``## <version>``, up to the next ``## `` heading, or None."""
    match = re.search(
        rf"^## {re.escape(version)}[ \t]*(?:\([^)\n]*\))?[ \t]*\n(.*?)(?=^## |\Z)",
        changelog,
        flags=re.MULTILINE | re.DOTALL,
    )
    if match is None:
        return None
    notes = match.group(1).strip()
    return notes or None


def _compat_spec(version: str) -> str:
    """Return the compatible version range for ``version`` (e.g. ``>=0.4.0,<0.5``)."""
    parts = version.split(".")
    major = int(parts[0])
    minor = int(parts[1]) if len(parts) > 1 else 0
    if major == 0:
        return f">={version},<0.{minor + 1}"
    return f">={version},<{major + 1}"


def problems(tag: str, root: Path = ROOT) -> list[str]:
    """Every reason ``tag`` cannot be released from ``root``. Empty means it can."""
    found: list[str] = []
    core = _project(root / "pyproject.toml")
    software = _project(root / "packages/software/pyproject.toml")
    evals = _project(root / "packages/evals/pyproject.toml")
    version = str(core["version"])
    compat = _compat_spec(version)
    if tag != f"v{version}":
        found.append(f"the tag is {tag}, but pyproject.toml says version {version}")
    if software["version"] != version:
        found.append(
            f"the software package is version {software['version']}, the core is {version}"
        )
    software_deps = software.get("dependencies")
    if not isinstance(software_deps, list) or f"pydantic-ai-factory{compat}" not in software_deps:
        found.append(f"the software package does not require pydantic-ai-factory{compat}")
    if evals["version"] != version:
        found.append(f"the evals package is version {evals['version']}, the core is {version}")
    evals_deps = evals.get("dependencies")
    if not isinstance(evals_deps, list) or f"pydantic-ai-factory{compat}" not in evals_deps:
        found.append(f"the evals package does not require pydantic-ai-factory{compat}")
    optional_deps = core.get("optional-dependencies")
    if not isinstance(optional_deps, dict):
        found.append("pyproject.toml is missing [project.optional-dependencies]")
    else:
        extras = cast("dict[str, object]", optional_deps)
        for extra in REQUIRED_EXTRAS:
            if extra not in extras:
                found.append(f"pyproject.toml is missing optional extra [{extra}]")
        if extras.get("software") != [f"pydantic-ai-factory-software{compat}"]:
            found.append(
                f"the [software] extra does not require pydantic-ai-factory-software{compat}"
            )
        if extras.get("evals") != [f"pydantic-ai-factory-evals{compat}"]:
            found.append(f"the [evals] extra does not require pydantic-ai-factory-evals{compat}")
    for label, rel in (
        ("the core", "src/pydantic_ai_factory/__init__.py"),
        ("the software package", "packages/software/src/pydantic_ai_factory_software/__init__.py"),
        ("the evals package", "packages/evals/src/pydantic_ai_factory_evals/__init__.py"),
    ):
        declared = _init_version(root / rel)
        if declared != version:
            found.append(f"{label} __version__ in {rel} is {declared!r}, expected {version!r}")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    if release_notes(changelog, version) is None:
        found.append(f"CHANGELOG.md has no '## {version}' heading with lines under it")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a release tag and print its notes.")
    parser.add_argument("tag", help="the tag being released, such as v0.1.0")
    parser.add_argument("--notes", type=Path, help="write the release notes to this file")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    args = parser.parse_args(argv)
    found = problems(args.tag, args.root)
    for problem in found:
        print(f"release: {problem}", file=sys.stderr)
    if found:
        return 1
    if args.notes is not None:
        version = args.tag.removeprefix("v")
        changelog = (args.root / "CHANGELOG.md").read_text(encoding="utf-8")
        args.notes.write_text(f"{release_notes(changelog, version)}\n", encoding="utf-8")
    print(f"release: {args.tag} can be released")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
