"""Write the API reference: one Markdown page per public module, from its docstrings.

The pages go into ``docs/api/``, which git ignores: the docstrings are the only source.
The docs site runs this before it builds, and ``tests/test_api_reference.py`` runs it to
check that every exported name has a docstring.

    uv run python scripts/api_reference.py [--out docs/api]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import griffe

ROOT = Path(__file__).resolve().parents[1]
SEARCH_PATHS = [str(ROOT / p) for p in ("src", "packages/software/src", "packages/evals/src")]


@dataclass(frozen=True)
class Page:
    """One reference page: a module and how it is introduced."""

    module: str
    lead: str


PAGES = (
    Page(
        "pydantic_ai_factory",
        "The core: factories, stations, gates, approvals, stores and runtimes.",
    ),
    Page(
        "pydantic_ai_factory.methodologies", "The built-in methodologies and their evidence types."
    ),
    Page("pydantic_ai_factory.serve", "The web board and the worker that serve a factory."),
    Page("pydantic_ai_factory.ofs", "Loading and exporting Open Factory Spec files."),
    Page(
        "pydantic_ai_factory_software",
        "The experimental software factory: its stations, packs and workspaces.",
    ),
    Page(
        "pydantic_ai_factory_software.methodologies",
        "The software methodologies. It also re-exports every core methodology.",
    ),
    Page("pydantic_ai_factory_evals", "The evaluation framework for factories and stations."),
)


@dataclass
class Report:
    """What a run found: the names with no docstring, by module."""

    undocumented: dict[str, list[str]] = field(default_factory=dict[str, list[str]])


def slug(module: str) -> str:
    """The page's file name, without ``.md``."""
    return module.replace("_", "-").replace(".", "-")


def load(module: str) -> griffe.Module:
    """Load ``module`` statically, from the repository's source folders."""
    top = module.split(".", 1)[0]
    package = griffe.load(
        top,
        search_paths=SEARCH_PATHS,
        resolve_aliases=True,
        resolve_external=True,
        docstring_parser="sphinx",
    )
    found = package if "." not in module else package[module.split(".", 1)[1]]
    if not isinstance(found, griffe.Module):
        raise TypeError(f"{module} is not a module")
    return found


_ROLE = re.compile(r":(?:py:)?[a-z]+:`~?([^`]+)`")


def _role(match: re.Match[str]) -> str:
    """A Sphinx role as code: ``:class:`~a.B``` becomes `B`, ``:class:`a.B``` stays whole."""
    target = match.group(1)
    return f"`{target.split('.')[-1] if '~' in match.group(0) else target}`"


def markdown(text: str) -> str:
    """Turn a reStructuredText docstring into Markdown, as far as these docstrings need."""
    text = _ROLE.sub(_role, text)
    text = re.sub(r"``([^`]+)``", r"`\1`", text)
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.rstrip().endswith("::"):
            head = line.rstrip()[:-2].rstrip()
            if head:
                out.append(head + ":")
            i += 1
            while i < len(lines) and not lines[i].strip():
                i += 1
            block: list[str] = []
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                block.append(lines[i])
                i += 1
            while block and not block[-1].strip():
                block.pop()
            indent = min((len(b) - len(b.lstrip()) for b in block if b.strip()), default=0)
            out += ["", '```python test="skip"', *(b[indent:] for b in block), "```", ""]
            continue
        out.append(line)
        i += 1
    return "\n".join(out).strip()


def signature(obj: griffe.Object, name: str | None = None) -> str | None:
    """The object's signature under ``name`` (its own by default), or ``None`` for a module."""
    name = name or obj.name
    if isinstance(obj, griffe.Function):
        params = [_param(p) for p in obj.parameters]
        returns = f" -> {obj.returns}" if obj.returns else ""
        prefix = "async def" if "async" in obj.labels else "def"
        return _call(f"{prefix} {name}", params, returns)
    if isinstance(obj, griffe.Class):
        params = [_param(p) for p in obj.parameters if p.name != "self"]
        return _call(f"class {name}", params, "")
    if isinstance(obj, griffe.Attribute):
        annotation = f": {obj.annotation}" if obj.annotation else ""
        value = f" = {obj.value}" if obj.value is not None and len(str(obj.value)) <= 120 else ""
        return f"{name}{annotation}{value}"
    return None


def _call(head: str, params: list[str], tail: str) -> str:
    """``head(params)tail`` on one line, or one parameter a line when that is too long."""
    line = f"{head}({', '.join(params)}){tail}"
    if len(line) <= 88 or not params:
        return line
    return f"{head}(\n" + "".join(f"    {p},\n" for p in params) + f"){tail}"


def _param(p: griffe.Parameter) -> str:
    stars = {"var_positional": "*", "var_keyword": "**"}.get(p.kind.name if p.kind else "", "")
    annotation = f": {p.annotation}" if p.annotation else ""
    default = f" = {p.default}" if p.default is not None else ""
    return f"{stars}{p.name}{annotation}{default}"


def _members(cls: griffe.Class) -> Iterator[griffe.Object]:
    for name, member in cls.members.items():
        if name.startswith("_") or member.is_alias or not member.docstring:
            continue
        if isinstance(member, griffe.Function | griffe.Attribute):
            yield member


def render(page: Page, report: Report) -> str:
    """The Markdown for one page, noting undocumented names in ``report``."""
    module = load(page.module)
    own: dict[str, list[str]] = {"Classes": [], "Functions": [], "Constants": []}
    reexported: dict[str, list[str]] = {}
    undocumented: list[str] = []
    for name in module.exports or ():
        name = str(name)
        if name.startswith("__"):
            continue
        member = module[name]
        target = member.final_target if member.is_alias else member
        home = _home(target.module.path)
        if home != page.module:
            reexported.setdefault(home, []).append(name)
            continue
        if not target.docstring or not target.docstring.value.strip():
            undocumented.append(name)
        kind = "Classes" if target.is_class else "Functions" if target.is_function else "Constants"
        own[kind].append(_entry(name, target))
    if undocumented:
        report.undocumented[page.module] = undocumented
    parts = [
        f"---\ntitle: {json.dumps(page.module)}\ndescription: {json.dumps(page.lead)}\n---\n",
        f"# `{page.module}`\n",
        page.lead + "\n",
    ]
    if module.docstring:
        parts.append(markdown(module.docstring.value) + "\n")
    for kind, entries in own.items():
        if entries:
            parts += [f"## {kind}\n", *entries]
    for home, names in reexported.items():
        listing = ", ".join(f"[`{n}`]({slug(home)}.md#{n.lower()})" for n in names)
        parts.append(f"## Re-exported from `{home}`\n\n{listing}\n")
    return "\n".join(parts)


def _home(origin: str) -> str:
    """The page that documents a name defined in module ``origin``: the longest match."""
    matches = [p.module for p in PAGES if origin == p.module or origin.startswith(p.module + ".")]
    if not matches:
        raise LookupError(f"no reference page covers {origin}")
    return max(matches, key=len)


def _entry(name: str, obj: griffe.Object) -> str:
    parts = [f"### {name}\n"]
    sig = signature(obj, name)
    if sig:
        parts.append(f'```python test="skip"\n{sig}\n```\n')
    if obj.docstring:
        parts.append(markdown(obj.docstring.value) + "\n")
    if isinstance(obj, griffe.Class):
        for member in _members(obj):
            parts.append(f"#### {name}.{member.name}\n")
            msig = signature(member)
            if msig:
                parts.append(f'```python test="skip"\n{msig}\n```\n')
            parts.append(markdown(member.docstring.value) + "\n")  # type: ignore[union-attr]
    return "\n".join(parts)


def write(out: Path) -> Report:
    """Write every page and an index into ``out``; return what was undocumented."""
    out.mkdir(parents=True, exist_ok=True)
    report = Report()
    rows: list[str] = []
    for page in PAGES:
        (out / f"{slug(page.module)}.md").write_text(
            render(page, report), encoding="utf-8", newline="\n"
        )
        rows.append(f"| [`{page.module}`]({slug(page.module)}.md) | {page.lead} |")
    index = (
        "---\ntitle: API reference\ndescription: Every public name, from its docstring.\n---\n\n"
        "# API reference\n\nOne page per public module, generated from the docstrings.\n\n"
        "| Module | What it holds |\n|---|---|\n" + "\n".join(rows) + "\n"
    )
    (out / "index.md").write_text(index, encoding="utf-8", newline="\n")
    return report


def main() -> int:
    """Write the reference; exit 1 if any exported name has no docstring."""
    parser = argparse.ArgumentParser(description="Write the API reference from the docstrings.")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "api")
    report = write(parser.parse_args().out)
    for module, names in report.undocumented.items():
        print(f"{module}: no docstring for {', '.join(names)}", file=sys.stderr)
    return 1 if report.undocumented else 0


if __name__ == "__main__":
    sys.exit(main())
