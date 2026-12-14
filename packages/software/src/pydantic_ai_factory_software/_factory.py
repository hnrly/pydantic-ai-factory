"""The software factory: Design -> Build -> Quality -> Release with 3-tier configuration."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import Factory, FactoryDefinitionError, Rework, Station
from pydantic_ai_factory.factory import Accept
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    HoldoutScenario,
    HoldoutVerification,
    ReviewStage,
)

from ._build import BuildBundle, build_station
from ._design import Design
from ._quality import CleanRoomRunner, QualityReport, RiskPolicy, quality_station
from ._release import CIHealer, Forge, ReleaseReport, StackedPRs, release_station
from ._station import design_review, design_station
from .methodologies import InnerLoopValidation, SpecDriven, TestDriven, ValidationCheck

DEFAULT_SOFTWARE_MODEL = "anthropic:claude-opus-5-5"
"""Default model used by ``SoftwareFactory()`` when ``PYDANTIC_AI_FACTORY_MODEL`` is unset."""

SoftwarePreset = Literal["standard", "tdd-strict", "fast-fix", "minimal"]
"""Built-in configuration presets for :meth:`SoftwareFactory.from_preset`."""

_VALID_PRESETS: tuple[str, ...] = ("standard", "tdd-strict", "fast-fix", "minimal")
_UNSET: Any = object()


def _resolve_model(model: Any) -> Model | str:
    if model is _UNSET:
        return os.environ.get("PYDANTIC_AI_FACTORY_MODEL", DEFAULT_SOFTWARE_MODEL)
    if isinstance(model, str):
        if not model:
            raise FactoryDefinitionError(
                "factory 'software'",
                ["give it a model, such as SoftwareFactory('anthropic:claude-opus-5-5')"],
            )
        return model
    if isinstance(model, Model):
        return cast(Model, model)
    raise FactoryDefinitionError(
        "factory 'software'",
        ["give it a model, such as SoftwareFactory('anthropic:claude-opus-5-5')"],
    )


@dataclass(frozen=True, init=False, eq=False, kw_only=True)
class SoftwareFactory(Factory):
    """A ready-made factory for building software: Design, Build, Quality, and Release.

    Supports three tiers of configuration:

    1. **Zero-config / Presets**: ``SoftwareFactory()`` or
       ``SoftwareFactory.from_preset("standard" | "tdd-strict" | "fast-fix" | "minimal", ...)``.
    2. **Methodology kwargs**: ``design_method=``, ``build_methodologies=``,
       ``quality_review=``, ``quality_holdout=``.
    3. **Full station overrides**: pass custom ``design=``, ``build=``, ``quality=``,
       and/or ``release=`` stations directly.

    It is a :class:`Factory`, so ``run_sync``, ``resume_sync``, ``intake`` and ``agents()``
    work unchanged.
    """

    def __init__(
        self,
        model: Model | str = _UNSET,
        *,
        workspace: AbstractCapability[Any] | None = None,
        design: Station[str, Design] | None = None,
        build: Station[Any, BuildBundle] | None = None,
        quality: Station[Any, QualityReport] | None = None,
        release: Station[Any, ReleaseReport] | None = None,
        design_method: AbstractCapability[Any] | None = _UNSET,
        build_methodologies: Sequence[AbstractCapability[Any]] | None = None,
        quality_review: CompartmentalizedReview | bool | None = None,
        quality_holdout: HoldoutVerification | Sequence[HoldoutScenario] | None = None,
        repairs: int = 2,
        accept: Accept | None = None,
    ) -> None:
        resolved_model = _resolve_model(model)

        if build is None and build_methodologies is not None:
            if workspace is None:
                raise FactoryDefinitionError(
                    "factory 'software'",
                    ["build_methodologies requires a workspace capability"],
                )
            build = build_station(
                resolved_model,
                workspace=workspace,
                methods=build_methodologies,
            )

        if quality is None and (quality_review is not None or quality_holdout is not None):
            if build is None:
                raise FactoryDefinitionError(
                    "factory 'software'",
                    ["quality_review/quality_holdout requires a build station"],
                )
            quality = quality_station(
                resolved_model,
                review=quality_review if quality_review is not None else True,
                holdout=quality_holdout,
            )

        if quality is not None and build is None:
            raise FactoryDefinitionError(
                "factory 'software'",
                ["quality requires a build station so Quality receives a BuildBundle"],
            )
        if release is not None and quality is None:
            raise FactoryDefinitionError(
                "factory 'software'",
                ["release requires a quality station so Release receives a QualityReport"],
            )

        if design is None:
            if design_method is _UNSET:
                design = design_station(resolved_model, workspace=workspace)
            else:
                design = design_station(resolved_model, method=design_method, workspace=workspace)

        stations: list[Station[Any, Any]] = [design]
        rework = [Rework(design, limit=repairs, on_limit="escalate")]
        if build is not None:
            stations.append(build)
            rework.append(Rework(build, limit=repairs, on_limit="escalate"))
        if quality is not None:
            stations.append(quality)
            rework.append(Rework(quality, to=build, limit=repairs, on_limit="escalate"))
        if release is not None and build is not None:
            stations.append(release)
            rework.append(Rework(release, to=build, limit=repairs, on_limit="escalate"))

        super().__init__(
            "software",
            stations,
            rework=rework,
            accept=accept,
            version="2",
        )

    @classmethod
    def from_preset(
        cls,
        preset: SoftwarePreset,
        *,
        model: Model | str = _UNSET,
        workspace: AbstractCapability[Any] | None = None,
        repo_path: str | Path | None = None,
        checks: Sequence[tuple[str, str]] = (),
        clean_room_runner: CleanRoomRunner | None = None,
        holdout: HoldoutVerification | Sequence[HoldoutScenario] | None = None,
        forge: Forge | None = None,
        base_branch: str = "main",
        stacked_prs: StackedPRs | None = None,
        ci_healer: CIHealer | None = None,
        repairs: int = 2,
        accept: Accept | None = None,
    ) -> SoftwareFactory:
        """Build a :class:`SoftwareFactory` from a named preset.

        Presets:

        - ``"standard"``: Design (Elephant Goldfish) -> Build (InnerLoopValidation) ->
          Quality (3-stage CompartmentalizedReview + Green Lane) -> Release (when ``forge`` is set).
        - ``"tdd-strict"``: Design -> Build (InnerLoopValidation + TestDriven + SpecDriven) ->
          Quality (3-stage CompartmentalizedReview + HoldoutVerification + strict RiskPolicy) ->
          Release (when ``forge`` is set).
        - ``"fast-fix"``: Lightweight Design (1 review round) -> Build (InnerLoopValidation) ->
          Quality (1-stage general review + generous Green Lane) -> Release (when ``forge`` is set).
        - ``"minimal"``: Bare Design with no methodology (and bare Build/Quality/Release when
          ``workspace`` / ``forge`` are provided).
        """
        if preset not in _VALID_PRESETS:
            raise FactoryDefinitionError(
                "SoftwareFactory.from_preset",
                [f"unknown preset {preset!r}; choose from {', '.join(_VALID_PRESETS)}"],
            )
        resolved_model = _resolve_model(model)

        design_st: Station[str, Design]
        build_st: Station[Any, BuildBundle] | None = None
        quality_st: Station[Any, QualityReport] | None = None
        release_st: Station[Any, ReleaseReport] | None = None

        if preset == "minimal":
            design_st = design_station(resolved_model, method=None, workspace=workspace)
            if workspace is not None:
                build_st = build_station(resolved_model, workspace=workspace)
                quality_st = quality_station(
                    resolved_model,
                    repo_path=repo_path,
                    checks=checks,
                    clean_room_runner=clean_room_runner,
                    review=False,
                    holdout=holdout,
                )
        elif preset == "fast-fix":
            design_st = design_station(
                resolved_model,
                method=replace(
                    design_review(resolved_model, workspace=workspace),
                    rounds=1,
                    clean_rounds=1,
                ),
                workspace=workspace,
            )
            if workspace is not None:
                build_methods: list[AbstractCapability[Any]] = []
                if checks:
                    build_methods.append(
                        InnerLoopValidation(
                            checks=tuple(ValidationCheck(name=n, command=c) for n, c in checks)
                        )
                    )
                build_st = build_station(
                    resolved_model,
                    workspace=workspace,
                    methods=build_methods,
                )
                quality_st = quality_station(
                    resolved_model,
                    repo_path=repo_path,
                    checks=checks,
                    clean_room_runner=clean_room_runner,
                    review=CompartmentalizedReview(
                        stages=(
                            ReviewStage(
                                "general",
                                "Check correctness, edge cases, and regressions in the diff.",
                            ),
                        )
                    ),
                    holdout=holdout,
                    risk_policy=RiskPolicy(green_lane_threshold=0.6),
                )
        elif preset == "tdd-strict":
            design_st = design_station(resolved_model, workspace=workspace)
            if workspace is not None:
                strict_methods: list[AbstractCapability[Any]] = [
                    TestDriven(),
                    SpecDriven(),
                ]
                if checks:
                    strict_methods.insert(
                        0,
                        InnerLoopValidation(
                            checks=tuple(ValidationCheck(name=n, command=c) for n, c in checks)
                        ),
                    )
                build_st = build_station(
                    resolved_model,
                    workspace=workspace,
                    methods=strict_methods,
                )
                quality_st = quality_station(
                    resolved_model,
                    repo_path=repo_path,
                    checks=checks,
                    clean_room_runner=clean_room_runner,
                    review=True,
                    holdout=holdout,
                    risk_policy=RiskPolicy(green_lane_threshold=0.2),
                )
        else:  # "standard"
            design_st = design_station(resolved_model, workspace=workspace)
            if workspace is not None:
                std_methods: list[AbstractCapability[Any]] = []
                if checks:
                    std_methods.append(
                        InnerLoopValidation(
                            checks=tuple(ValidationCheck(name=n, command=c) for n, c in checks)
                        )
                    )
                build_st = build_station(
                    resolved_model,
                    workspace=workspace,
                    methods=std_methods,
                )
                quality_st = quality_station(
                    resolved_model,
                    repo_path=repo_path,
                    checks=checks,
                    clean_room_runner=clean_room_runner,
                    review=True,
                    holdout=holdout,
                )

        if forge is not None:
            if quality_st is None:
                raise FactoryDefinitionError(
                    "SoftwareFactory.from_preset",
                    ["forge requires a workspace so Build, Quality, and Release can be wired"],
                )
            release_st = release_station(
                forge=forge,
                base_branch=base_branch,
                stacked_prs=stacked_prs,
                ci_healer=ci_healer,
            )

        return cls(
            resolved_model,
            design=design_st,
            build=build_st,
            quality=quality_st,
            release=release_st,
            repairs=repairs,
            accept=accept,
        )
