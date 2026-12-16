"""Warp Open Factory Spec (OFS) directory loader, compiler, and exporter.

Loads and executes real Warp OFS directory repositories (``factory.yaml``,
``stages/*.md``, ``workers/<name>/worker.md``, ``workers/<name>/skills/``,
``skills/*/SKILL.md``, ``automations/<name>/automation.md``, ``webhooks/*.yaml``,
``runners/*.yaml``, ``scorers/<slug>/scorer.md``, and ``benchmarks/``) directly onto
Pydantic AI :class:`~pydantic_ai.Agent` instances, :class:`pydantic_ai_harness.Skills`
(``read_files=True``), typed :class:`~pydantic_ai_factory.Station` objects,
:class:`~pydantic_ai_factory.Factory`, and :mod:`pydantic_ai_factory.triggers`.
"""

from __future__ import annotations

import posixpath
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.agent.abstract import AbstractAgent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model
from pydantic_ai_harness.skills import Skills

from ..artifacts import OutputFormat
from ..factory import Factory, Goal, Rework, Signal
from ..gates import Gate
from ..methodologies._resources import (
    load_directory_skills,
    resolve_contained_realpath,
)
from ..stations import Budget, Checkpoint, Station, StationContext
from ..triggers import (
    CronTrigger,
    GitHubTrigger,
    SlackTrigger,
    WebhookEvent,
    WebhookTrigger,
    github_goal,
    slack_goal,
)
from ._codec import (
    agent_instructions as _agent_instructions,
)
from ._codec import (
    agent_model_name as _agent_model_name,
)
from ._codec import (
    export_gate_ref as _export_gate_ref,
)
from ._codec import (
    export_methodology_refs as _export_methodology_refs,
)
from ._codec import (
    from_approval as _from_approval,
)
from ._codec import (
    from_budget as _from_budget,
)
from ._codec import (
    import_yaml as _import_yaml,
)
from ._codec import (
    resolve_gate as _resolve_gate,
)
from ._codec import (
    resolve_methodology as _resolve_methodology,
)
from ._codec import (
    to_approval as _to_approval,
)
from ._codec import (
    to_budget as _to_budget,
)
from ._directory_schema import (
    WARP_OFS_SCHEMA_VERSION,
    OFSAutomationSpec,
    OFSBenchmarkSuiteSpec,
    OFSBenchmarkTaskSpec,
    OFSBlueprint,
    OFSBlueprintEdge,
    OFSBlueprintStage,
    OFSBlueprintStart,
    OFSDirectoryBundle,
    OFSFactoryDirectorySpec,
    OFSPathError,
    OFSRepository,
    OFSRunnerSpec,
    OFSScorerSpec,
    OFSTrigger,
    OFSWebhookSpec,
    OFSWorkerSpec,
)
from ._schema import (
    OFSBudget,
    OFSCheckpoint,
    OFSResolutionError,
    OFSRework,
    OFSStationExtensions,
    OFSValidationError,
)

_CRON_DESCRIPTORS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_GITHUB_EVENT_MAP: dict[str, tuple[str, str | None]] = {
    "issue_created": ("issues", "opened"),
    "issue_opened": ("issues", "opened"),
    "issue_labeled": ("issues", "labeled"),
    "issue_assigned": ("issues", "assigned"),
    "issue_comment_created": ("issue_comment", "created"),
    "pull_request_opened": ("pull_request", "opened"),
    "pull_request_labeled": ("pull_request", "labeled"),
    "pull_request_closed": ("pull_request", "closed"),
    "pull_request_merged": ("pull_request", "closed"),
    "pull_request_review_submitted": ("pull_request_review", "submitted"),
    "push": ("push", None),
}


def _resolve_contained_path(root: Path, rel_path: str | Path) -> Path:
    """Resolve ``rel_path`` strictly inside ``root`` using ``resolve_contained_realpath``.

    Rejects empty paths, absolute paths, ``..`` segments, and symlinks whose target
    escapes ``root``.
    """
    raw = str(rel_path).replace("\\", "/")
    if not raw or not raw.strip():
        raise OFSPathError("OFS file path must be non-empty.")
    if raw.startswith("/") or Path(raw).is_absolute():
        raise OFSPathError(f"OFS path {raw!r} must be relative to the Factory root.")
    # Reject Windows drive prefixes (e.g. 'C:foo') on any platform.
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        raise OFSPathError(f"OFS path {raw!r} must be relative to the Factory root.")
    parts = [part for part in raw.split("/") if part]
    if any(part == ".." for part in parts):
        raise OFSPathError(f"OFS path {raw!r} must not contain '..' traversal segments.")

    normalized_posix = "/" + "/".join(parts)
    contained = resolve_contained_realpath(root, normalized_posix)
    if contained.startswith("/__outside__/"):
        raise OFSPathError(f"OFS path {raw!r} resolves outside the Factory root {str(root)!r}.")
    rel_inside = contained.lstrip("/")
    return root.resolve() / rel_inside if rel_inside else root.resolve()


def _load_yaml_mapping(yaml_text: str, *, source: str) -> dict[str, Any]:
    """Safely parse a YAML mapping, rejecting duplicate mapping keys per Warp OFS §3."""
    yaml = _import_yaml()

    class _UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
        pass

    def _construct_mapping(loader: Any, node: Any, deep: bool = False) -> dict[Any, Any]:
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in mapping:
                raise OFSValidationError(f"Duplicate YAML key {key!r} in {source}.")
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    _UniqueKeyLoader.add_constructor(  # type: ignore[attr-defined]
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _construct_mapping,
    )

    try:
        loaded = yaml.load(yaml_text, Loader=_UniqueKeyLoader)
    except OFSValidationError:
        raise
    except Exception as exc:
        raise OFSValidationError(f"Invalid YAML in {source}: {exc}") from exc

    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise OFSValidationError(f"Expected a YAML mapping in {source}.")
    return cast(dict[str, Any], loaded)


def _parse_frontmatter(text: str, *, source: str) -> tuple[dict[str, Any], str]:
    """Parse Warp OFS YAML frontmatter (``---`` fenced) + raw Markdown body."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        raise OFSValidationError(
            f"{source} must begin with a YAML frontmatter opening '---' fence."
        )
    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break
    if closing_idx is None:
        raise OFSValidationError(f"{source} is missing a closing '---' YAML frontmatter fence.")
    fm_text = "\n".join(lines[1:closing_idx])
    body = "\n".join(lines[closing_idx + 1 :])
    frontmatter = _load_yaml_mapping(fm_text, source=source) if fm_text.strip() else {}
    return frontmatter, body.strip()


def _parse_stage_dict(
    stage_name: str,
    raw: dict[str, Any],
    *,
    root: Path,
) -> OFSBlueprintStage:
    """Parse one blueprint stage mapping, resolving ``prompt: { file: ... }`` safely."""
    data = dict(raw)
    data["name"] = stage_name

    # Resolve prompt: inline string OR { file: "<relative-path>" }.
    raw_prompt = data.get("prompt")
    if isinstance(raw_prompt, dict):
        prompt_map = cast(dict[str, Any], raw_prompt)
        unknown = [k for k in prompt_map if k != "file" and not str(k).startswith("x-")]
        if unknown or "file" not in prompt_map or not isinstance(prompt_map["file"], str):
            raise OFSValidationError(
                f"Stage {stage_name!r} prompt object must declare a string 'file' path."
            )
        rel_file = prompt_map["file"]
        prompt_path = _resolve_contained_path(root, rel_file)
        if not prompt_path.is_file():
            raise OFSValidationError(
                f"Stage {stage_name!r} prompt file {rel_file!r} does not exist."
            )
        data["prompt"] = prompt_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
        data["prompt_file"] = rel_file

    # Extract x-pydantic-factory budget/rework/approval extensions on the stage if present.
    ext_raw = data.get("x-pydantic-factory")
    if isinstance(ext_raw, dict):
        ext_map = dict(cast(dict[str, Any], ext_raw))
        if "budget" in ext_map and ext_map["budget"] is not None:
            data["x_budget"] = OFSBudget.model_validate(ext_map["budget"])
        if "rework" in ext_map and ext_map["rework"] is not None:
            data["x_rework"] = OFSRework.model_validate(ext_map["rework"])
        if "approval" in ext_map and ext_map["approval"] is not None:
            raw_app = ext_map["approval"]
            data["x_approval"] = (
                raw_app if isinstance(raw_app, bool) else OFSCheckpoint.model_validate(raw_app)
            )

    # Parse nested inline scope stages recursively.
    raw_nested = data.get("stages")
    if isinstance(raw_nested, dict):
        nested_stages: dict[str, OFSBlueprintStage] = {}
        for child_name, child_raw in cast(dict[str, Any], raw_nested).items():
            if not isinstance(child_raw, dict):
                raise OFSValidationError(
                    f"Nested stage {child_name!r} in {stage_name!r} must be a mapping."
                )
            nested_stages[str(child_name)] = _parse_stage_dict(
                str(child_name),
                cast(dict[str, Any], child_raw),
                root=root,
            )
        data["stages"] = nested_stages

    try:
        return OFSBlueprintStage.model_validate(data)
    except ValidationError as exc:
        raise OFSValidationError(f"Invalid blueprint stage {stage_name!r}: {exc}") from exc


def _parse_blueprint(raw: dict[str, Any], *, root: Path) -> OFSBlueprint:
    data = dict(raw)
    raw_stages = data.get("stages")
    if isinstance(raw_stages, dict):
        parsed_stages: dict[str, OFSBlueprintStage] = {}
        for st_name, st_raw in cast(dict[str, Any], raw_stages).items():
            if not isinstance(st_raw, dict):
                raise OFSValidationError(f"Blueprint stage {st_name!r} must be a mapping.")
            parsed_stages[str(st_name)] = _parse_stage_dict(
                str(st_name),
                cast(dict[str, Any], st_raw),
                root=root,
            )
        data["stages"] = parsed_stages
    try:
        return OFSBlueprint.model_validate(data)
    except ValidationError as exc:
        raise OFSValidationError(f"Invalid blueprint in factory.yaml: {exc}") from exc


def _collect_all_stages(
    stages: Mapping[str, OFSBlueprintStage],
    *,
    seen: set[str],
) -> dict[str, OFSBlueprintStage]:
    """Collect every stage name recursively and enforce global uniqueness."""
    collected: dict[str, OFSBlueprintStage] = {}
    for name, st in stages.items():
        if name in seen:
            raise OFSValidationError(f"Duplicate blueprint stage name {name!r}.")
        seen.add(name)
        collected[name] = st
        if st.stages:
            collected.update(_collect_all_stages(st.stages, seen=seen))
    return collected


def _verify_skills_dir_contained(root: Path, skills_dir: Path) -> tuple[str, ...]:
    """Verify every discovered skill folder and ``SKILL.md`` stays inside ``root``."""
    rel_skills = skills_dir.relative_to(root.resolve()).as_posix()
    _resolve_contained_path(root, rel_skills)
    names: list[str] = []
    for child in sorted(skills_dir.iterdir(), key=lambda p: p.name):
        child_rel = f"{rel_skills}/{child.name}"
        resolved_child = _resolve_contained_path(root, child_rel)
        if not resolved_child.is_dir():
            continue
        skill_md_rel = f"{child_rel}/SKILL.md"
        resolved_md = _resolve_contained_path(root, skill_md_rel)
        if resolved_md.is_file():
            names.append(child.name)
    return tuple(names)


def parse_ofs_directory(directory: str | Path) -> OFSFactoryDirectorySpec:
    """Parse and validate a Warp Open Factory Spec directory tree.

    Enforces contained path resolution via :func:`resolve_contained_realpath`,
    duplicate-key rejection in YAML, frontmatter parsing for ``worker.md`` /
    ``automation.md`` / ``scorer.md``, and cross-file invariants.
    """
    root_path = Path(directory).expanduser().resolve()
    if not root_path.is_dir():
        raise OFSValidationError(f"OFS directory does not exist: {directory!r}")

    factory_yaml_path = _resolve_contained_path(root_path, "factory.yaml")
    if not factory_yaml_path.is_file():
        raise OFSValidationError(f"Missing required factory.yaml in {str(root_path)!r}")

    raw_factory = _load_yaml_mapping(
        factory_yaml_path.read_text(encoding="utf-8"),
        source="factory.yaml",
    )
    if "schemaVersion" not in raw_factory:
        raise OFSValidationError(
            "factory.yaml in a Warp OFS directory must declare 'schemaVersion'."
        )

    # Parse runners/<name>.yaml
    runners: dict[str, OFSRunnerSpec] = {}
    runners_dir = root_path / "runners"
    if runners_dir.exists():
        resolved_runners_dir = _resolve_contained_path(root_path, "runners")
        if resolved_runners_dir.is_dir():
            for path in sorted(resolved_runners_dir.iterdir(), key=lambda p: p.name):
                if path.suffix not in {".yaml", ".yml"}:
                    continue
                resolved = _resolve_contained_path(root_path, f"runners/{path.name}")
                if not resolved.is_file():
                    continue
                raw_runner = _load_yaml_mapping(
                    resolved.read_text(encoding="utf-8"),
                    source=f"runners/{path.name}",
                )
                raw_runner["name"] = path.stem
                try:
                    runners[path.stem] = OFSRunnerSpec.model_validate(raw_runner)
                except ValidationError as exc:
                    raise OFSValidationError(f"Invalid runner {path.name!r}: {exc}") from exc

    # Parse webhooks/<name>.yaml
    webhooks: dict[str, OFSWebhookSpec] = {}
    webhooks_dir = root_path / "webhooks"
    if webhooks_dir.exists():
        resolved_webhooks_dir = _resolve_contained_path(root_path, "webhooks")
        if resolved_webhooks_dir.is_dir():
            for path in sorted(resolved_webhooks_dir.iterdir(), key=lambda p: p.name):
                if path.suffix not in {".yaml", ".yml"}:
                    continue
                resolved = _resolve_contained_path(root_path, f"webhooks/{path.name}")
                if not resolved.is_file():
                    continue
                raw_webhook = _load_yaml_mapping(
                    resolved.read_text(encoding="utf-8"),
                    source=f"webhooks/{path.name}",
                )
                raw_webhook["name"] = path.stem
                try:
                    webhooks[path.stem] = OFSWebhookSpec.model_validate(raw_webhook)
                except ValidationError as exc:
                    raise OFSValidationError(f"Invalid webhook {path.name!r}: {exc}") from exc

    # Discover factory-wide skills/*/SKILL.md
    factory_skills_dir: Path | None = None
    factory_skill_names: tuple[str, ...] = ()
    candidate_skills = root_path / "skills"
    if candidate_skills.exists():
        resolved_skills = _resolve_contained_path(root_path, "skills")
        if resolved_skills.is_dir():
            factory_skill_names = _verify_skills_dir_contained(root_path, resolved_skills)
            if factory_skill_names:
                factory_skills_dir = resolved_skills

    # Parse workers/<name>/worker.md + workers/<name>/skills/**
    workers: dict[str, OFSWorkerSpec] = {}
    workers_dir = root_path / "workers"
    if workers_dir.exists():
        resolved_workers_dir = _resolve_contained_path(root_path, "workers")
        if resolved_workers_dir.is_dir():
            for child in sorted(resolved_workers_dir.iterdir(), key=lambda p: p.name):
                resolved_child = _resolve_contained_path(root_path, f"workers/{child.name}")
                if not resolved_child.is_dir():
                    continue
                worker_md_rel = f"workers/{child.name}/worker.md"
                worker_md = _resolve_contained_path(root_path, worker_md_rel)
                if not worker_md.is_file():
                    continue
                fm, body = _parse_frontmatter(
                    worker_md.read_text(encoding="utf-8"),
                    source=worker_md_rel,
                )
                worker_skills_dir: Path | None = None
                worker_skill_names: tuple[str, ...] = ()
                ws_candidate = resolved_child / "skills"
                if ws_candidate.exists():
                    resolved_ws = _resolve_contained_path(root_path, f"workers/{child.name}/skills")
                    if resolved_ws.is_dir():
                        worker_skill_names = _verify_skills_dir_contained(root_path, resolved_ws)
                        if worker_skill_names:
                            worker_skills_dir = resolved_ws
                worker_data = dict(fm)
                worker_data["name"] = child.name
                worker_data["prompt"] = body
                worker_data["skills_dir"] = worker_skills_dir
                worker_data["skill_names"] = worker_skill_names
                try:
                    workers[child.name] = OFSWorkerSpec.model_validate(worker_data)
                except ValidationError as exc:
                    raise OFSValidationError(f"Invalid worker {worker_md_rel!r}: {exc}") from exc

    # Parse blueprint (if declared)
    blueprint: OFSBlueprint | None = None
    all_stages: dict[str, OFSBlueprintStage] = {}
    if "blueprint" in raw_factory and raw_factory["blueprint"] is not None:
        raw_bp = raw_factory["blueprint"]
        if not isinstance(raw_bp, dict):
            raise OFSValidationError("factory.yaml 'blueprint' must be a mapping.")
        blueprint = _parse_blueprint(cast(dict[str, Any], raw_bp), root=root_path)
        all_stages = _collect_all_stages(blueprint.stages, seen=set())

    # Parse automations/<name>/automation.md
    automations: dict[str, OFSAutomationSpec] = {}
    automations_dir = root_path / "automations"
    if automations_dir.exists():
        resolved_auto_dir = _resolve_contained_path(root_path, "automations")
        if resolved_auto_dir.is_dir():
            for child in sorted(resolved_auto_dir.iterdir(), key=lambda p: p.name):
                resolved_child = _resolve_contained_path(root_path, f"automations/{child.name}")
                if not resolved_child.is_dir():
                    continue
                auto_rel = f"automations/{child.name}/automation.md"
                auto_md = _resolve_contained_path(root_path, auto_rel)
                if not auto_md.is_file():
                    continue
                fm, body = _parse_frontmatter(
                    auto_md.read_text(encoding="utf-8"),
                    source=auto_rel,
                )
                auto_data = dict(fm)
                auto_data["name"] = child.name
                auto_data["prompt"] = body
                try:
                    automations[child.name] = OFSAutomationSpec.model_validate(auto_data)
                except ValidationError as exc:
                    raise OFSValidationError(f"Invalid automation {auto_rel!r}: {exc}") from exc

    # Parse scorers/<slug>/scorer.md
    scorers: dict[str, OFSScorerSpec] = {}
    scorer_names_seen: set[str] = set()
    scorers_dir = root_path / "scorers"
    if scorers_dir.exists():
        resolved_scorers_dir = _resolve_contained_path(root_path, "scorers")
        if resolved_scorers_dir.is_dir():
            for child in sorted(resolved_scorers_dir.iterdir(), key=lambda p: p.name):
                resolved_child = _resolve_contained_path(root_path, f"scorers/{child.name}")
                if not resolved_child.is_dir():
                    continue
                scorer_rel = f"scorers/{child.name}/scorer.md"
                scorer_md = _resolve_contained_path(root_path, scorer_rel)
                if not scorer_md.is_file():
                    continue
                fm, body = _parse_frontmatter(
                    scorer_md.read_text(encoding="utf-8"),
                    source=scorer_rel,
                )
                scorer_data = dict(fm)
                scorer_data["slug"] = child.name
                if not scorer_data.get("name"):
                    scorer_data["name"] = child.name
                scorer_data["rubric"] = body
                try:
                    sc = OFSScorerSpec.model_validate(scorer_data)
                except ValidationError as exc:
                    raise OFSValidationError(f"Invalid scorer {scorer_rel!r}: {exc}") from exc
                if sc.name in scorer_names_seen:
                    raise OFSValidationError(f"Duplicate scorer name {sc.name!r}.")
                scorer_names_seen.add(sc.name)
                scorers[child.name] = sc

    # Parse benchmarks/<suite-slug>/suite.yaml & tasks/<task-slug>.yaml
    benchmarks: dict[str, OFSBenchmarkSuiteSpec] = {}
    suite_names_seen: set[str] = set()
    benchmarks_dir = root_path / "benchmarks"
    if benchmarks_dir.exists():
        resolved_bench_dir = _resolve_contained_path(root_path, "benchmarks")
        if resolved_bench_dir.is_dir():
            for child in sorted(resolved_bench_dir.iterdir(), key=lambda p: p.name):
                resolved_child = _resolve_contained_path(root_path, f"benchmarks/{child.name}")
                if not resolved_child.is_dir():
                    continue
                suite_rel = f"benchmarks/{child.name}/suite.yaml"
                suite_file = _resolve_contained_path(root_path, suite_rel)
                if not suite_file.is_file():
                    continue
                raw_suite = _load_yaml_mapping(
                    suite_file.read_text(encoding="utf-8"),
                    source=suite_rel,
                )
                task_slugs: Any = raw_suite.get("tasks") or []
                if not isinstance(task_slugs, list):
                    raise OFSValidationError(f"{suite_rel} 'tasks' must be a list of task slugs.")
                parsed_tasks: list[OFSBenchmarkTaskSpec] = []
                tasks_dir_rel = f"benchmarks/{child.name}/tasks"
                tasks_dir_path = resolved_child / "tasks"
                existing_task_slugs: set[str] = set()
                if tasks_dir_path.exists():
                    resolved_tasks_dir = _resolve_contained_path(root_path, tasks_dir_rel)
                    if resolved_tasks_dir.is_dir():
                        for tfile in sorted(resolved_tasks_dir.iterdir(), key=lambda p: p.name):
                            if tfile.suffix in {".yaml", ".yml"}:
                                existing_task_slugs.add(tfile.stem)
                listed_slugs = [str(s) for s in cast(list[Any], task_slugs)]
                if len(set(listed_slugs)) != len(listed_slugs):
                    raise OFSValidationError(f"{suite_rel} contains duplicate task slugs.")
                for slug in listed_slugs:
                    t_rel = f"{tasks_dir_rel}/{slug}.yaml"
                    t_path = _resolve_contained_path(root_path, t_rel)
                    if not t_path.is_file():
                        raise OFSValidationError(
                            f"Benchmark suite {child.name!r} references missing task {t_rel!r}."
                        )
                    raw_task = _load_yaml_mapping(
                        t_path.read_text(encoding="utf-8"),
                        source=t_rel,
                    )
                    raw_task["slug"] = slug
                    try:
                        parsed_tasks.append(OFSBenchmarkTaskSpec.model_validate(raw_task))
                    except ValidationError as exc:
                        raise OFSValidationError(
                            f"Invalid benchmark task {t_rel!r}: {exc}"
                        ) from exc
                unlisted = existing_task_slugs - set(listed_slugs)
                if unlisted:
                    raise OFSValidationError(
                        f"Benchmark suite {child.name!r} has unlisted task file(s): "
                        f"{', '.join(sorted(unlisted))}."
                    )
                suite_data = dict(raw_suite)
                suite_data["slug"] = child.name
                suite_data["tasks"] = parsed_tasks
                try:
                    suite = OFSBenchmarkSuiteSpec.model_validate(suite_data)
                except ValidationError as exc:
                    raise OFSValidationError(
                        f"Invalid benchmark suite {suite_rel!r}: {exc}"
                    ) from exc
                if suite.name in suite_names_seen:
                    raise OFSValidationError(f"Duplicate benchmark suite name {suite.name!r}.")
                suite_names_seen.add(suite.name)
                benchmarks[child.name] = suite

    # Assemble and validate top-level directory spec
    factory_data = dict(raw_factory)
    factory_data["root"] = root_path
    factory_data["blueprint"] = blueprint
    factory_data["workers"] = workers
    factory_data["skills_dir"] = factory_skills_dir
    factory_data["skill_names"] = factory_skill_names
    factory_data["automations"] = automations
    factory_data["webhooks"] = webhooks
    factory_data["runners"] = runners
    factory_data["scorers"] = scorers
    factory_data["benchmarks"] = benchmarks

    try:
        spec = OFSFactoryDirectorySpec.model_validate(factory_data)
    except ValidationError as exc:
        raise OFSValidationError(f"Invalid Warp OFS factory.yaml: {exc}") from exc

    _validate_cross_file_invariants(spec, all_stages)
    return spec


def _validate_cross_file_invariants(
    spec: OFSFactoryDirectorySpec,
    all_stages: Mapping[str, OFSBlueprintStage],
) -> None:
    """Enforce Warp OFS §5 cross-file invariants."""
    has_shared_blueprint = spec.blueprint is not None and spec.blueprint.extends is not None
    if not has_shared_blueprint:
        if not spec.workers:
            raise OFSValidationError(
                "Warp OFS directory must declare at least one worker under "
                "workers/<name>/worker.md."
            )
        foremen = [w.name for w in spec.workers.values() if w.worker_role == "foreman"]
        if len(foremen) != 1:
            raise OFSValidationError(
                f"Warp OFS directory must have exactly one foreman worker, found {foremen!r}."
            )

    # Validate runner references
    def _check_runner(ref: str | None, *, where: str) -> None:
        if ref is not None and ref not in spec.runners:
            raise OFSValidationError(
                f"{where} references unknown runner {ref!r} (no runners/{ref}.yaml)."
            )

    _check_runner(spec.worker_defaults.runner, where="workerDefaults")
    if spec.scorer_defaults is not None:
        _check_runner(spec.scorer_defaults.runner, where="scorerDefaults")
    for worker in spec.workers.values():
        _check_runner(worker.runner, where=f"worker {worker.name!r}")
        if worker.spawnable_by is not None:
            if spec.blueprint is not None:
                raise OFSValidationError(
                    f"Worker {worker.name!r} cannot declare spawnableBy when factory.yaml "
                    "defines a blueprint."
                )
            for caller in worker.spawnable_by:
                if caller not in spec.workers:
                    raise OFSValidationError(
                        f"Worker {worker.name!r} spawnableBy references unknown worker {caller!r}."
                    )

    # Validate blueprint references
    if spec.blueprint is not None and spec.blueprint.extends is None:
        bp_worker = spec.blueprint.worker
        if bp_worker is None or bp_worker not in spec.workers:
            raise OFSValidationError(f"blueprint.worker {bp_worker!r} does not exist in workers/.")
        if spec.workers[bp_worker].worker_role != "foreman":
            raise OFSValidationError(
                f"blueprint.worker {bp_worker!r} must have workerRole: foreman."
            )
        for st in all_stages.values():
            if st.extends is None and st.worker is not None and st.worker not in spec.workers:
                raise OFSValidationError(
                    f"Blueprint stage {st.name!r} references unknown worker {st.worker!r}."
                )

    # Validate automation references
    for auto in spec.automations.values():
        _check_runner(auto.runner, where=f"automation {auto.name!r}")
        if auto.worker is not None and auto.worker not in spec.workers:
            raise OFSValidationError(
                f"Automation {auto.name!r} references unknown worker {auto.worker!r}."
            )
        if auto.stage is not None:
            if spec.blueprint is None:
                raise OFSValidationError(
                    f"Automation {auto.name!r} targets stage {auto.stage!r} but factory.yaml "
                    "declares no blueprint."
                )
            if auto.stage not in all_stages:
                raise OFSValidationError(
                    f"Automation {auto.name!r} references unknown blueprint stage {auto.stage!r}."
                )

    # Validate scorer references
    for sc in spec.scorers.values():
        _check_runner(sc.runner, where=f"scorer {sc.name!r}")
        if sc.workers:
            for w_name in sc.workers:
                if w_name not in spec.workers:
                    raise OFSValidationError(
                        f"Scorer {sc.name!r} references unknown worker {w_name!r}."
                    )
        if sc.stages:
            if spec.blueprint is None:
                raise OFSValidationError(
                    f"Scorer {sc.name!r} targets stages but factory.yaml declares no blueprint."
                )
            for st_name in sc.stages:
                if st_name not in all_stages:
                    raise OFSValidationError(
                        f"Scorer {sc.name!r} references unknown blueprint stage {st_name!r}."
                    )

    # Validate benchmark references
    for suite in spec.benchmarks.values():
        if suite.worker is not None and suite.worker not in spec.workers:
            raise OFSValidationError(
                f"Benchmark suite {suite.name!r} references unknown worker {suite.worker!r}."
            )
        if suite.stage is not None and (spec.blueprint is None or suite.stage not in all_stages):
            raise OFSValidationError(
                f"Benchmark suite {suite.name!r} references unknown stage {suite.stage!r}."
            )


def _effective_worker_model(
    worker: OFSWorkerSpec,
    spec: OFSFactoryDirectorySpec,
    override_model: Model | str | None,
) -> Model | str:
    """Resolve effective model for a worker following Warp OFS §4 inheritance."""
    if override_model is not None:
        return override_model

    raw: str | None = None
    if worker.model is not None:
        raw = worker.model
    elif worker.harness is not None and worker.harness.model:
        raw = worker.harness.model
    elif spec.worker_defaults.model is not None:
        raw = spec.worker_defaults.model
    elif spec.worker_defaults.harness is not None and spec.worker_defaults.harness.model:
        raw = spec.worker_defaults.harness.model

    if raw and raw != "auto":
        return raw
    if spec.x_pydantic_factory is not None and spec.x_pydantic_factory.default_model:
        return spec.x_pydantic_factory.default_model
    raise OFSValidationError(
        f"Worker {worker.name!r} resolves to model 'auto' (or unset); pass an explicit "
        "`model=...` to load_ofs_directory / compile_ofs_bundle or configure a concrete "
        "model / `x-pydantic-factory.default_model`."
    )


def _build_worker_skills(
    worker: OFSWorkerSpec,
    spec: OFSFactoryDirectorySpec,
) -> Skills[Any] | None:
    """Build layered ``pydantic_ai_harness.Skills(..., read_files=True)`` for a worker.

    Worker-scoped skills (``workers/<name>/skills/``) take precedence over factory-wide
    skills (``skills/``) on name collision per Warp OFS §4.
    """
    layers: list[Skills[Any]] = []
    overridden = set(worker.skill_names)
    if worker.skills_dir is not None:
        worker_layer = load_directory_skills(
            worker.skills_dir,
            duplicate_names="keep_first",
            read_files=True,
        )
        if worker_layer is not None:
            layers.append(worker_layer)
    if spec.skills_dir is not None:
        remaining = tuple(name for name in spec.skill_names if name not in overridden)
        if remaining:
            factory_layer = load_directory_skills(
                spec.skills_dir,
                include=remaining,
                duplicate_names="keep_first",
                read_files=True,
            )
            if factory_layer is not None:
                layers.append(factory_layer)
    if not layers:
        return None
    if len(layers) == 1:
        return layers[0]
    return cast("Skills[Any]", Skills.combine(layers))


def _resolve_ext_methodologies(
    ext: OFSStationExtensions | None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None,
    *,
    allow_imports: bool,
) -> list[AbstractCapability[Any]]:
    if ext is None:
        return []
    refs: list[str] = []
    if ext.methodology:
        refs.append(ext.methodology)
    if ext.methodologies:
        for ref in ext.methodologies:
            if ref not in refs:
                refs.append(ref)
    return [_resolve_methodology(ref, methodologies, allow_imports=allow_imports) for ref in refs]


def _build_worker_agent(
    worker: OFSWorkerSpec,
    spec: OFSFactoryDirectorySpec,
    *,
    model: Model | str | None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None,
    extra_capabilities: Sequence[AbstractCapability[Any]] = (),
    allow_imports: bool,
) -> Agent[Any, str]:
    if worker.extends is not None:
        raise OFSResolutionError(
            f"Worker {worker.name!r} uses shared component extends={worker.extends!r}, "
            "which requires an external shared-component resolver."
        )
    caps: list[AbstractCapability[Any]] = []
    skills_cap = _build_worker_skills(worker, spec)
    if skills_cap is not None:
        caps.append(skills_cap)
    caps.extend(
        _resolve_ext_methodologies(
            worker.x_pydantic_factory,
            methodologies,
            allow_imports=allow_imports,
        )
    )
    caps.extend(extra_capabilities)

    effective_model = _effective_worker_model(worker, spec, model)
    return Agent(
        effective_model,
        name=worker.name,
        instructions=worker.prompt or None,
        description=worker.description,
        capabilities=caps or None,
        defer_model_check=True,
    )


def _stage_checkpoint(stage: OFSBlueprintStage) -> bool | Checkpoint:
    """Convert Warp blueprint human ``gates`` (or ``x-pydantic-factory.approval``) to Checkpoint."""
    if stage.x_approval is not None:
        return _to_approval(stage.x_approval)
    if not stage.gates:
        return False
    reasons: list[str] = []
    approvers: list[str] = []
    for gate_name, gate_spec in stage.gates.items():
        summary = f"[{gate_name}] {gate_spec.prompt.strip()}"
        if gate_spec.when:
            summary += f" (when: {gate_spec.when.strip()})"
        reasons.append(summary)
        if gate_spec.x_pydantic_factory:
            raw_approvers = gate_spec.x_pydantic_factory.get("approvers")
            if isinstance(raw_approvers, list):
                for item in cast(list[Any], raw_approvers):
                    if isinstance(item, str) and item not in approvers:
                        approvers.append(item)
    return Checkpoint(
        approvers=tuple(approvers),
        reason="\n".join(reasons),
    )


def _ordered_stage_names(
    start: OFSBlueprintStart,
    stages: Mapping[str, OFSBlueprintStage],
) -> list[str]:
    """Order stages starting from ``start.to`` while preserving declared order for the rest."""
    order: list[str] = []
    seen: set[str] = set()

    def _visit(name: str) -> None:
        if name == "end" or name in seen or name not in stages:
            return
        seen.add(name)
        order.append(name)
        st = stages[name]
        if isinstance(st.to, str):
            _visit(st.to)
        else:
            for edge in st.to:
                _visit(edge.stage)

    if isinstance(start.to, str):
        _visit(start.to)
    else:
        for edge in start.to:
            _visit(edge.stage)

    for name in stages:
        if name not in seen:
            order.append(name)
    return order


def _compile_leaf_stage(
    stage: OFSBlueprintStage,
    worker_agent: Agent[Any, str],
    *,
    input_type: type[Any],
    spec: OFSFactoryDirectorySpec,
    model: Model | str | None,
    gates: Mapping[str, Gate[Any]] | None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None,
    allow_imports: bool,
) -> Station[Any, str]:
    ext = stage.x_pydantic_factory
    stage_gate = (
        _resolve_gate(ext.gate, gates, allow_imports=allow_imports) if ext and ext.gate else None
    )
    stage_methods = _resolve_ext_methodologies(
        ext,
        methodologies,
        allow_imports=allow_imports,
    )
    stage_agent: Agent[Any, str]
    if stage_methods:
        worker_spec = spec.workers[cast(str, stage.worker)]
        stage_agent = _build_worker_agent(
            worker_spec,
            spec,
            model=model,
            methodologies=methodologies,
            extra_capabilities=stage_methods,
            allow_imports=allow_imports,
        )
    else:
        stage_agent = worker_agent

    stage_prompt = (stage.prompt or "").strip()
    stage_inputs = (stage.inputs or "").strip()
    stage_outputs = (stage.outputs or "").strip()

    async def _run_stage(ctx: StationContext[Any], item: Any) -> str:
        parts: list[str] = []
        if stage_prompt:
            parts.append(stage_prompt)
        if stage_inputs:
            parts.append(f"Expected inputs: {stage_inputs}")
        if stage_outputs:
            parts.append(f"Expected outputs: {stage_outputs}")
        text_in = item.as_prompt() if isinstance(item, Goal) else str(item)
        parts.append(f"Input:\n{text_in}")
        result = await ctx.run_agent(stage_agent, "\n\n".join(parts))
        return str(result.output)

    output_fmt = OutputFormat(ext.output_format) if ext and ext.output_format else None
    return Station(
        name=stage.name,
        function=_run_stage,
        input_type=input_type,
        output_type=str,
        gate=stage_gate,
        version="1",
        agents=(stage_agent,),
        approval=_stage_checkpoint(stage),
        budget=_to_budget(stage.x_budget),
        output_format=output_fmt,
    )


def _compile_scope(
    name: str,
    start: OFSBlueprintStart,
    stages: Mapping[str, OFSBlueprintStage],
    worker_agents: Mapping[str, Agent[Any, str]],
    *,
    spec: OFSFactoryDirectorySpec,
    model: Model | str | None,
    gates: Mapping[str, Gate[Any]] | None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None,
    allow_imports: bool,
    factory_version: str = "1",
    factory_budget: Budget | None = None,
    entry_input_type: type[Any] = Goal,
) -> Factory:
    ordered_names = _ordered_stage_names(start, stages)
    compiled_stations: list[Station[Any, Any]] = []
    stations_by_name: dict[str, Station[Any, Any]] = {}
    stage_positions: dict[str, int] = {}

    for idx, st_name in enumerate(ordered_names):
        st_spec = stages[st_name]
        stage_input_type = entry_input_type if idx == 0 else str
        if st_spec.extends is not None:
            raise OFSResolutionError(
                f"Blueprint stage {st_name!r} uses shared component extends={st_spec.extends!r}, "
                "which requires an external shared-component resolver."
            )
        if st_spec.start is not None and st_spec.stages is not None:
            sub_factory = _compile_scope(
                f"{name}:{st_name}",
                st_spec.start,
                st_spec.stages,
                worker_agents,
                spec=spec,
                model=model,
                gates=gates,
                methodologies=methodologies,
                allow_imports=allow_imports,
                entry_input_type=stage_input_type,
            )
            ext = st_spec.x_pydantic_factory
            sub_gate = (
                _resolve_gate(ext.gate, gates, allow_imports=allow_imports)
                if ext and ext.gate
                else None
            )
            compiled = sub_factory.as_station(
                name=st_name,
                gate=sub_gate,
                approval=_stage_checkpoint(st_spec),
                budget=_to_budget(st_spec.x_budget),
            )
        else:
            worker_name = cast(str, st_spec.worker)
            compiled = _compile_leaf_stage(
                st_spec,
                worker_agents[worker_name],
                input_type=stage_input_type,
                spec=spec,
                model=model,
                gates=gates,
                methodologies=methodologies,
                allow_imports=allow_imports,
            )
        compiled_stations.append(compiled)
        stations_by_name[st_name] = compiled
        stage_positions[st_name] = idx

    # Build bounded Rework rules when a station has a gate and either explicit x_rework
    # or a backward blueprint transition to an earlier stage.
    rework_rules: list[Rework] = []
    for st_name in ordered_names:
        st_spec = stages[st_name]
        src_station = stations_by_name[st_name]
        if src_station.gate is None:
            continue
        if st_spec.x_rework is not None:
            rw = st_spec.x_rework
            target = stations_by_name.get(rw.to) if rw.to is not None else None
            if rw.to is not None and target is None:
                raise OFSResolutionError(
                    f"Rework target {rw.to!r} on stage {st_name!r} does not exist."
                )
            rework_rules.append(
                Rework(
                    station=src_station,
                    to=target,
                    limit=rw.limit,
                    on_limit=rw.on_limit,
                    identical_failure_limit=rw.identical_failure_limit,
                )
            )
            continue
        # Detect backward transition in blueprint edges
        edges = (
            (OFSBlueprintEdge(stage=st_spec.to, when="always"),)
            if isinstance(st_spec.to, str)
            else st_spec.to
        )
        src_pos = stage_positions[st_name]
        for edge in edges:
            tgt_pos = stage_positions.get(edge.stage)
            if tgt_pos is not None and tgt_pos <= src_pos:
                rework_rules.append(
                    Rework(
                        station=src_station,
                        to=stations_by_name[edge.stage],
                        limit=3,
                        on_limit="escalate",
                    )
                )
                break

    return Factory(
        name,
        compiled_stations,
        rework=rework_rules,
        version=factory_version,
        budget=factory_budget,
    )


def _normalize_cron(expr: str) -> str:
    stripped = expr.strip()
    return _CRON_DESCRIPTORS.get(stripped.lower(), stripped)


def _default_goal_mapper(source_name: str) -> Any:
    def _map(signal: Signal[Any]) -> Goal:
        payload = signal.payload
        if isinstance(payload, WebhookEvent):
            return Goal(f"Handle webhook '{source_name}' payload: {payload.payload}")
        return Goal(f"Handle trigger '{source_name}' payload: {payload}")

    return _map


def _automation_goal_mapper(automation: OFSAutomationSpec, base_mapper: Any) -> Any:
    prompt = automation.prompt.strip()
    if not prompt:
        return base_mapper if base_mapper is not None else _default_goal_mapper(automation.name)

    def _map(signal: Signal[Any]) -> Goal:
        if base_mapper is not None:
            base_goal = base_mapper(signal)
            return Goal(f"{prompt}\n\n{base_goal.objective}")
        payload = signal.payload
        if isinstance(payload, WebhookEvent):
            return Goal(f"{prompt}\n\nWebhook payload: {payload.payload}")
        return Goal(f"{prompt}\n\nTrigger payload: {payload}")

    return _map


def build_ofs_triggers(
    spec: OFSFactoryDirectorySpec,
    *,
    secrets: Mapping[str, str] | None = None,
) -> tuple[OFSTrigger, ...]:
    """Compile Warp OFS ``automations/`` and ``webhooks/`` into typed Triggers."""
    secret_map = secrets or {}
    built: list[OFSTrigger] = []
    bound_webhooks: set[str] = set()

    for auto in spec.automations.values():
        if not auto.enabled:
            continue
        for idx, trig in enumerate(auto.triggers):
            suffix = "" if len(auto.triggers) == 1 else f"-{idx + 1}"
            trig_name = f"{auto.name}{suffix}"
            provider = trig.provider.lower()
            flt = trig.filter

            if provider == "schedule" and trig.event == "cron_fired" and trig.schedule is not None:
                sched_name = trig.schedule.name or trig_name
                cron_expr = _normalize_cron(trig.schedule.cron)
                built.append(
                    CronTrigger(
                        schedule=cron_expr,
                        name=sched_name,
                        timezone="UTC",
                        to_goal=_automation_goal_mapper(auto, None),
                    )
                )
            elif provider == "github":
                ev_name, act_name = _GITHUB_EVENT_MAP.get(trig.event, (trig.event, None))
                repos = tuple(str(r) for r in cast(list[Any], flt.get("repos") or []))
                labels = tuple(str(lbl) for lbl in cast(list[Any], flt.get("labels") or []))
                built.append(
                    GitHubTrigger(
                        name=trig_name,
                        events=(ev_name,),
                        actions=(act_name,) if act_name else (),
                        labels=labels,
                        repositories=repos,
                        to_goal=_automation_goal_mapper(auto, github_goal),
                    )
                )
            elif provider == "slack":
                channels = tuple(str(c) for c in cast(list[Any], flt.get("channels") or []))
                event_types = (trig.event,) if trig.event else ()
                built.append(
                    SlackTrigger(
                        name=trig_name,
                        event_types=event_types,
                        channels=channels,
                        to_goal=_automation_goal_mapper(auto, slack_goal),
                    )
                )
            elif provider == "webhook":
                wh_name = str(flt.get("webhook") or trig.event)
                wh_spec = spec.webhooks.get(wh_name)
                if wh_spec is not None:
                    bound_webhooks.add(wh_spec.name)
                    if not wh_spec.enabled:
                        continue
                    wh_secret = secret_map.get(wh_spec.secret_name)
                    if not wh_secret:
                        continue
                    delivery_hdr = wh_spec.delivery_id_header or "X-Delivery-Id"
                else:
                    # Without a declared webhook spec & secret, never expose an unsigned endpoint.
                    continue
                built.append(
                    WebhookTrigger(
                        name=trig_name,
                        secret=wh_secret,
                        delivery_id_header=delivery_hdr,
                        to_goal=_automation_goal_mapper(auto, None),
                    )
                )

    for wh in spec.webhooks.values():
        if not wh.enabled or wh.name in bound_webhooks:
            continue
        wh_secret = secret_map.get(wh.secret_name)
        if not wh_secret:
            continue
        built.append(
            WebhookTrigger(
                name=wh.name,
                secret=wh_secret,
                delivery_id_header=wh.delivery_id_header or "X-Delivery-Id",
                to_goal=_default_goal_mapper(wh.name),
            )
        )

    return tuple(built)


def compile_ofs_bundle(
    spec: OFSFactoryDirectorySpec,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    secrets: Mapping[str, str] | None = None,
    allow_imports: bool = False,
) -> OFSDirectoryBundle:
    """Compile a parsed :class:`OFSFactoryDirectorySpec` into an :class:`OFSDirectoryBundle`.

    Returns the executable :class:`Factory`, compiled :class:`Agent` workers (with layered
    ``pydantic_ai_harness.Skills(..., read_files=True)``), typed :class:`Trigger` bindings,
    and structured metadata for runners, scorers, benchmarks, webhooks, and automations.
    """
    worker_agents: dict[str, Agent[Any, str]] = {
        w_name: _build_worker_agent(
            worker_spec,
            spec,
            model=model,
            methodologies=methodologies,
            allow_imports=allow_imports,
        )
        for w_name, worker_spec in spec.workers.items()
    }

    factory_version = "1"
    factory_budget: Budget | None = None
    if spec.x_pydantic_factory is not None:
        raw_extra = spec.x_pydantic_factory.model_extra or {}
        if isinstance(raw_extra.get("version"), str):
            factory_version = cast(str, raw_extra["version"])
        if raw_extra.get("budget") is not None:
            factory_budget = _to_budget(OFSBudget.model_validate(raw_extra["budget"]))

    if spec.blueprint is not None:
        if spec.blueprint.extends is not None:
            raise OFSResolutionError(
                f"Blueprint uses shared component extends={spec.blueprint.extends!r}, "
                "which requires an external shared-component resolver."
            )
        if spec.blueprint.start is None:
            raise OFSValidationError("Local Warp OFS blueprint must declare a 'start' entry.")
        factory = _compile_scope(
            spec.name,
            spec.blueprint.start,
            spec.blueprint.stages,
            worker_agents,
            spec=spec,
            model=model,
            gates=gates,
            methodologies=methodologies,
            allow_imports=allow_imports,
            factory_version=factory_version,
            factory_budget=factory_budget,
        )
    else:
        # Blueprint-less Warp OFS directory: compile foreman first, then specialist workers.
        ordered_workers = sorted(
            spec.workers.values(),
            key=lambda w: (0 if w.worker_role == "foreman" else 1, w.name),
        )
        stations: list[Station[Any, Any]] = []
        for idx, w_spec in enumerate(ordered_workers):
            w_agent = worker_agents[w_spec.name]
            ext = w_spec.x_pydantic_factory
            w_gate = (
                _resolve_gate(ext.gate, gates, allow_imports=allow_imports)
                if ext and ext.gate
                else None
            )
            output_fmt = OutputFormat(ext.output_format) if ext and ext.output_format else None

            async def _run_worker(
                ctx: StationContext[Any],
                item: Any,
                _agent: Agent[Any, str] = w_agent,
            ) -> str:
                text_in = item.as_prompt() if isinstance(item, Goal) else str(item)
                result = await ctx.run_agent(_agent, text_in)
                return str(result.output)

            stations.append(
                Station(
                    name=w_spec.name,
                    function=_run_worker,
                    input_type=Goal if idx == 0 else str,
                    output_type=str,
                    gate=w_gate,
                    version="1",
                    agents=(w_agent,),
                    output_format=output_fmt,
                )
            )
        factory = Factory(
            spec.name,
            stations,
            version=factory_version,
            budget=factory_budget,
        )

    triggers = build_ofs_triggers(spec, secrets=secrets)
    return OFSDirectoryBundle(
        factory=factory,
        spec=spec,
        triggers=triggers,
        workers=worker_agents,
        runners=spec.runners,
        scorers=spec.scorers,
        benchmarks=spec.benchmarks,
        webhooks=spec.webhooks,
        automations=spec.automations,
    )


def compile_ofs_directory(
    spec: OFSFactoryDirectorySpec,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    allow_imports: bool = False,
) -> Factory:
    """Compile a parsed :class:`OFSFactoryDirectorySpec` into a runnable :class:`Factory`."""
    return compile_ofs_bundle(
        spec,
        model=model,
        gates=gates,
        methodologies=methodologies,
        allow_imports=allow_imports,
    ).factory


def load_ofs_bundle(
    directory: str | Path,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    secrets: Mapping[str, str] | None = None,
    allow_imports: bool = False,
) -> OFSDirectoryBundle:
    """Parse and compile a Warp OFS directory into an :class:`OFSDirectoryBundle`."""
    spec = parse_ofs_directory(directory)
    return compile_ofs_bundle(
        spec,
        model=model,
        gates=gates,
        methodologies=methodologies,
        secrets=secrets,
        allow_imports=allow_imports,
    )


def load_ofs_directory(
    directory: str | Path,
    *,
    model: Model | str | None = None,
    gates: Mapping[str, Gate[Any]] | None = None,
    methodologies: Mapping[str, AbstractCapability[Any]] | None = None,
    allow_imports: bool = False,
) -> Factory:
    """Load a Warp Open Factory Spec directory and compile it into a runnable :class:`Factory`."""
    return load_ofs_bundle(
        directory,
        model=model,
        gates=gates,
        methodologies=methodologies,
        allow_imports=allow_imports,
    ).factory


def _render_frontmatter_md(frontmatter: Mapping[str, Any], body: str) -> str:
    yaml = _import_yaml()
    fm_yaml = cast(str, yaml.safe_dump(dict(frontmatter), sort_keys=False)).strip()
    body_clean = body.strip()
    if body_clean:
        return f"---\n{fm_yaml}\n---\n{body_clean}\n"
    return f"---\n{fm_yaml}\n---\n"


def _ensure_contained_export_dir(dest_root: Path, rel_dir: str) -> Path:
    """Create ``dest_root / rel_dir`` while refusing any symlink along the path."""
    if not rel_dir or rel_dir == ".":
        return dest_root
    target = _resolve_contained_path(dest_root, rel_dir)
    current = dest_root
    for part in Path(rel_dir).parts:
        current = current / part
        if current.is_symlink():
            raise OFSPathError(f"Export destination contains symlink {rel_dir!r}.")
        current.mkdir(exist_ok=True)
    return _resolve_contained_path(dest_root, rel_dir) if target else target


def _write_contained_text(dest_root: Path, rel_path: str, content: str) -> Path:
    """Write ``content`` to ``dest_root / rel_path`` without following symlinks."""
    rel_parent = Path(rel_path).parent.as_posix()
    if rel_parent not in {"", "."}:
        _ensure_contained_export_dir(dest_root, rel_parent)
    raw_target = dest_root / rel_path
    if raw_target.is_symlink():
        raise OFSPathError(f"Refusing to overwrite symlink at export target {rel_path!r}.")
    resolved_target = _resolve_contained_path(dest_root, rel_path)
    resolved_target.write_text(content, encoding="utf-8")
    return resolved_target


def _copy_contained_dir(src_root: Path, src_dir: Path, dest_root: Path, dst_rel: str) -> None:
    """Copy a contained subdirectory without following escaping symlinks in source or destination."""
    rel = src_dir.relative_to(src_root.resolve()).as_posix()
    resolved_src = _resolve_contained_path(src_root, rel)
    _ensure_contained_export_dir(dest_root, dst_rel)
    for item in sorted(resolved_src.iterdir(), key=lambda p: p.name):
        item_rel = posixpath.join(rel, item.name)
        resolved_item = _resolve_contained_path(src_root, item_rel)
        target_rel = posixpath.join(dst_rel, item.name)
        if resolved_item.is_dir():
            _copy_contained_dir(src_root, resolved_item, dest_root, target_rel)
        elif resolved_item.is_file():
            raw_target = dest_root / target_rel
            if raw_target.is_symlink():
                raise OFSPathError(
                    f"Refusing to overwrite symlink at export target {target_rel!r}."
                )
            resolved_target = _resolve_contained_path(dest_root, target_rel)
            shutil.copy2(resolved_item, resolved_target)


def export_ofs_directory(
    target: Factory | OFSDirectoryBundle,
    target_dir: str | Path,
    *,
    default_model: str | None = None,
    repositories: Sequence[OFSRepository | Mapping[str, Any]] = (),
    schema_version: str = WARP_OFS_SCHEMA_VERSION,
) -> Path:
    """Export a :class:`Factory` (or :class:`OFSDirectoryBundle`) to a Warp OFS directory tree.

    Writes ``factory.yaml`` (``schemaVersion: "0.2.0"``), ``workers/<name>/worker.md``,
    and ``stages/<name>.md``, plus ``skills/``, ``workers/<name>/skills/``,
    ``automations/``, ``webhooks/``, ``runners/``, ``scorers/``, and ``benchmarks/`` when
    exporting from an :class:`OFSDirectoryBundle`.
    """
    yaml = _import_yaml()
    dest = Path(target_dir).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)

    bundle = target if isinstance(target, OFSDirectoryBundle) else None
    factory = bundle.factory if bundle is not None else cast(Factory, target)

    # Determine effective default model
    inferred_model = default_model
    if inferred_model is None and bundle is not None:
        inferred_model = bundle.spec.worker_defaults.model
    if inferred_model is None:
        for st in factory.stations:
            primary = st.agents[0] if st.agents else None
            if primary is not None:
                candidate = _agent_model_name(primary, None)
                if candidate:
                    inferred_model = candidate
                    break
    effective_default_model = inferred_model or "auto"

    # Repositories list
    repo_entries: list[dict[str, Any]] = []
    if repositories:
        for repo in repositories:
            if isinstance(repo, OFSRepository):
                repo_entries.append(repo.model_dump(mode="json", by_alias=True, exclude_none=True))
            else:
                repo_entries.append(dict(repo))
    elif bundle is not None:
        for repo in bundle.spec.repositories:
            repo_entries.append(repo.model_dump(mode="json", by_alias=True, exclude_none=True))

    # Build workers and blueprint stages from factory.stations
    rework_by_station: dict[str, Rework] = {rule.station.name: rule for rule in factory.rework}
    workers_written: dict[str, AbstractAgent[Any, Any] | None] = {}
    stages_map: dict[str, dict[str, Any]] = {}
    foreman_name: str | None = None
    if bundle is not None:
        if bundle.spec.blueprint is not None and bundle.spec.blueprint.worker:
            foreman_name = bundle.spec.blueprint.worker
        else:
            for orig_w in bundle.spec.workers.values():
                if orig_w.worker_role == "foreman":
                    foreman_name = orig_w.name
                    break
        for orig_name in bundle.spec.workers:
            workers_written[orig_name] = bundle.workers.get(orig_name)

    _ensure_contained_export_dir(dest, "stages")

    station_list = list(factory.stations)
    for idx, st in enumerate(station_list):
        primary_agent = st.agents[0] if st.agents else None
        worker_name = (
            primary_agent.name if primary_agent is not None and primary_agent.name else st.name
        )
        if foreman_name is None:
            foreman_name = worker_name
        if worker_name not in workers_written:
            workers_written[worker_name] = primary_agent

        # Stage prompt file at stages/<station_name>.md
        stage_prompt_text = f"Execute the {st.name} stage."
        if bundle is not None and bundle.spec.blueprint is not None:
            orig_stage = bundle.spec.blueprint.stages.get(st.name)
            if orig_stage is not None and orig_stage.prompt:
                stage_prompt_text = orig_stage.prompt
        stage_rel = f"stages/{st.name}.md"
        _write_contained_text(dest, stage_rel, stage_prompt_text.strip() + "\n")

        next_target = station_list[idx + 1].name if idx + 1 < len(station_list) else "end"
        rule = rework_by_station.get(st.name)
        to_value: str | list[dict[str, str]]
        if rule is not None:
            rework_target = rule.to.name if rule.to is not None else st.name
            to_value = [
                {"stage": rework_target, "when": "Gate failed and rework is required."},
                {"stage": next_target, "when": "Gate passed."},
            ]
        else:
            to_value = next_target

        stage_entry: dict[str, Any] = {
            "worker": worker_name,
            "prompt": {"file": stage_rel},
            "to": to_value,
        }

        # Export Checkpoint / approval as Warp blueprint human gate
        approval_spec = _from_approval(st.approval)
        if approval_spec is True:
            stage_entry["gates"] = {
                "human_approval": {
                    "prompt": f"Review and approve the output of stage '{st.name}'.",
                    "outputs": "approved or changes requested",
                }
            }
        elif isinstance(approval_spec, OFSCheckpoint):
            gate_payload: dict[str, Any] = {
                "prompt": approval_spec.reason
                or f"Review and approve the output of stage '{st.name}'.",
                "outputs": "approved or changes requested",
            }
            if approval_spec.approvers:
                gate_payload["x-pydantic-factory"] = {"approvers": list(approval_spec.approvers)}
            stage_entry["gates"] = {"human_approval": gate_payload}

        # Export x-pydantic-factory extensions (gate, methodologies, output_format, budget, rework)
        ext_payload: dict[str, Any] = {}
        gate_ref = _export_gate_ref(st.gate)
        if gate_ref is not None:
            ext_payload["gate"] = gate_ref
        method_refs = _export_methodology_refs(primary_agent)
        if len(method_refs) == 1:
            ext_payload["methodology"] = method_refs[0]
        elif len(method_refs) > 1:
            ext_payload["methodologies"] = method_refs
        if st.output_format is not None:
            ext_payload["output_format"] = st.output_format.value
        st_budget = _from_budget(st.budget)
        if st_budget is not None:
            ext_payload["budget"] = st_budget.model_dump(mode="json", exclude_none=True)
        if rule is not None:
            ext_payload["rework"] = OFSRework(
                to=rule.to.name if rule.to is not None else None,
                limit=rule.limit,
                on_limit=rule.on_limit,
                identical_failure_limit=rule.identical_failure_limit,
            ).model_dump(mode="json", exclude_none=True)
        if ext_payload:
            stage_entry["x-pydantic-factory"] = ext_payload

        stages_map[st.name] = stage_entry

    # Write workers/<name>/worker.md (+ worker skills if present in bundle)
    for w_name, agent in workers_written.items():
        w_rel = f"workers/{w_name}"
        _ensure_contained_export_dir(dest, w_rel)
        role = "foreman" if w_name == foreman_name else "custom"
        fm: dict[str, Any] = {"workerRole": role}
        if agent is not None:
            desc = getattr(agent, "description", None)
            if isinstance(desc, str) and desc:
                fm["description"] = desc
            w_model = _agent_model_name(agent, None)
            if w_model and w_model != effective_default_model:
                fm["model"] = w_model
            body = _agent_instructions(agent) or f"You are the {w_name} worker."
        else:
            body = f"You are the {w_name} worker."

        if bundle is not None and w_name in bundle.spec.workers:
            orig_w = bundle.spec.workers[w_name]
            if orig_w.runner:
                fm["runner"] = orig_w.runner
            if orig_w.skills_dir is not None:
                _copy_contained_dir(bundle.spec.root, orig_w.skills_dir, dest, f"{w_rel}/skills")

        _write_contained_text(dest, f"{w_rel}/worker.md", _render_frontmatter_md(fm, body))

    # Copy/write bundle-level Warp artifacts (skills, runners, webhooks, automations, etc.)
    if bundle is not None:
        if bundle.spec.skills_dir is not None:
            _copy_contained_dir(bundle.spec.root, bundle.spec.skills_dir, dest, "skills")
        for r_name, runner in bundle.runners.items():
            payload = runner.model_dump(
                mode="json", by_alias=True, exclude={"name"}, exclude_none=True
            )
            _write_contained_text(
                dest,
                f"runners/{r_name}.yaml",
                cast(str, yaml.safe_dump(payload, sort_keys=False)),
            )
        for wh_name, wh in bundle.webhooks.items():
            payload = wh.model_dump(mode="json", by_alias=True, exclude={"name"}, exclude_none=True)
            _write_contained_text(
                dest,
                f"webhooks/{wh_name}.yaml",
                cast(str, yaml.safe_dump(payload, sort_keys=False)),
            )
        for a_name, auto in bundle.automations.items():
            fm_auto = auto.model_dump(
                mode="json", by_alias=True, exclude={"name", "prompt"}, exclude_none=True
            )
            _write_contained_text(
                dest,
                f"automations/{a_name}/automation.md",
                _render_frontmatter_md(fm_auto, auto.prompt),
            )
        for s_slug, sc in bundle.scorers.items():
            fm_sc = sc.model_dump(
                mode="json", by_alias=True, exclude={"slug", "rubric"}, exclude_none=True
            )
            _write_contained_text(
                dest,
                f"scorers/{s_slug}/scorer.md",
                _render_frontmatter_md(fm_sc, sc.rubric),
            )
        for b_slug, suite in bundle.benchmarks.items():
            suite_payload = suite.model_dump(
                mode="json", by_alias=True, exclude={"slug", "tasks"}, exclude_none=True
            )
            suite_payload["tasks"] = [t.slug for t in suite.tasks]
            _write_contained_text(
                dest,
                f"benchmarks/{b_slug}/suite.yaml",
                cast(str, yaml.safe_dump(suite_payload, sort_keys=False)),
            )
            for task in suite.tasks:
                t_payload = task.model_dump(
                    mode="json", by_alias=True, exclude={"slug"}, exclude_none=True
                )
                _write_contained_text(
                    dest,
                    f"benchmarks/{b_slug}/tasks/{task.slug}.yaml",
                    cast(str, yaml.safe_dump(t_payload, sort_keys=False)),
                )

    # Assemble factory.yaml
    factory_yaml: dict[str, Any] = {
        "schemaVersion": schema_version,
        "name": factory.name,
        "repositories": repo_entries,
        "workerDefaults": {"model": effective_default_model},
    }
    if bundle is not None and bundle.spec.description:
        factory_yaml["description"] = bundle.spec.description
    if bundle is not None and bundle.spec.worker_defaults.runner:
        factory_yaml["workerDefaults"]["runner"] = bundle.spec.worker_defaults.runner
    if foreman_name is not None and station_list:
        factory_yaml["blueprint"] = {
            "worker": foreman_name,
            "start": {"to": station_list[0].name},
            "stages": stages_map,
        }

    factory_ext_payload: dict[str, Any] = {}
    if factory.version and factory.version != "0":
        factory_ext_payload["version"] = factory.version
    if default_model is not None:
        factory_ext_payload["default_model"] = default_model
    f_budget = _from_budget(factory.budget)
    if f_budget is not None:
        factory_ext_payload["budget"] = f_budget.model_dump(mode="json", exclude_none=True)
    if factory_ext_payload:
        factory_yaml["x-pydantic-factory"] = factory_ext_payload

    _write_contained_text(
        dest,
        "factory.yaml",
        cast(str, yaml.safe_dump(factory_yaml, sort_keys=False)),
    )
    return dest
