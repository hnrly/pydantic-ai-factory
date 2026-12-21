"""The API reference covers every exported name, each with a docstring."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from scripts import api_reference


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, api_reference.Report]:
    out = tmp_path_factory.mktemp("api")
    return out, api_reference.write(out)


def test_every_exported_name_has_a_docstring(written: tuple[Path, api_reference.Report]) -> None:
    _, report = written
    assert report.undocumented == {}


@pytest.mark.parametrize("page", api_reference.PAGES, ids=lambda page: page.module)
def test_every_exported_name_has_an_entry_on_its_page_or_a_link_to_one(
    written: tuple[Path, api_reference.Report], page: api_reference.Page
) -> None:
    out, _ = written
    text = (out / f"{api_reference.slug(page.module)}.md").read_text(encoding="utf-8")
    exported = [n for n in importlib.import_module(page.module).__all__ if not n.startswith("__")]
    missing = [n for n in exported if f"### {n}\n" not in text and f"[`{n}`](" not in text]
    assert missing == []


def test_the_index_links_every_page(written: tuple[Path, api_reference.Report]) -> None:
    out, _ = written
    index = (out / "index.md").read_text(encoding="utf-8")
    assert all(f"({api_reference.slug(page.module)}.md)" in index for page in api_reference.PAGES)
