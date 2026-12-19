"""Both distributions import, agree on a version and stay typed."""

from __future__ import annotations

import tomllib
from importlib import resources
from pathlib import Path

import pydantic_ai_factory
import pydantic_ai_factory_evals
import pydantic_ai_factory_software

ROOT = Path(__file__).resolve().parents[1]


def _version(pyproject: Path) -> str:
    return tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]


def test_each_package_reports_the_version_it_is_built_with() -> None:
    assert pydantic_ai_factory.__version__ == _version(ROOT / "pyproject.toml")
    assert pydantic_ai_factory_software.__version__ == _version(
        ROOT / "packages/software/pyproject.toml"
    )
    assert pydantic_ai_factory_evals.__version__ == _version(ROOT / "packages/evals/pyproject.toml")


def test_the_software_package_declares_core_range_and_coder_extra() -> None:
    software = tomllib.loads(
        (ROOT / "packages/software/pyproject.toml").read_text(encoding="utf-8")
    )
    major, minor, *_ = (int(part) for part in pydantic_ai_factory.__version__.split("."))
    upper = f"0.{minor + 1}" if major == 0 else str(major + 1)
    expected_core = f"pydantic-ai-factory>={pydantic_ai_factory.__version__},<{upper}"

    deps: list[str] = software["project"]["dependencies"]
    assert expected_core in deps
    assert any(dep.startswith("pydantic-ai-harness[coder]") for dep in deps)


def test_the_core_declares_no_dependency_on_a_domain_package() -> None:
    core = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras: dict[str, list[str]] = core.get("optional-dependencies", {})
    # Core runtime dependencies never depend on any sibling/domain package.
    assert not [name for name in core["dependencies"] if name.startswith("pydantic-ai-factory")]
    # Non-meta extras never depend on sibling/domain packages; only the thin
    # `[software]` and `[evals]` meta-extras may point to their companion packages.
    for extra_name, names in extras.items():
        if extra_name in {"software", "evals"}:
            continue
        assert not [name for name in names if name.startswith("pydantic-ai-factory")]


def test_all_packages_ship_type_information() -> None:
    for package in (
        "pydantic_ai_factory",
        "pydantic_ai_factory_software",
        "pydantic_ai_factory_evals",
    ):
        assert resources.files(package).joinpath("py.typed").is_file()
