"""The software factory: composable Design -> Build -> Quality -> Release."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import Factory, FactoryDefinitionError, Rework, Station
from pydantic_ai_factory.factory import Accept
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    HoldoutScenario,
    HoldoutVerification,
)

from ._build import BuildBundle, build_station
from ._design import Design
from ._packs import SoftwareMethodologies, default_methodologies
from ._quality import CleanRoomRunner, QualityReport, RiskPolicy, quality_station
from ._release import CIHealer, Forge, ReleaseReport, StackedPRs, release_station
from ._station import design_station

DEFAULT_SOFTWARE_MODEL = "anthropic:claude-opus-5-5"
"""Default model used by ``SoftwareFactory()`` when ``PYDANTIC_AI_FACTORY_MODEL`` is unset."""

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


def _infer_repo_path(workspace: AbstractCapability[Any] | None) -> Path | None:
    if workspace is None:
        return None
    for attr in ("repo_path", "working_dir"):
        raw = getattr(workspace, attr, None)
        if isinstance(raw, (str, Path)) and str(raw):
            return Path(raw)
    return None


@dataclass(frozen=True, init=False, eq=False, kw_only=True)
class SoftwareFactory(Factory):
    """A composable factory for building software: Design, Build, Quality, and Release.

    Ships a fast, high-signal lightweight default when ``methodologies`` is omitted:

    - **Design**: grounded ``design_station`` with repository skills and path checks
      (no forced 4-round Elephant Goldfish).
    - **Build** (when ``workspace`` is set): :class:`InnerLoopValidation` +
      :class:`VerificationBeforeCompletion`.
    - **Quality** (when ``workspace`` is set): clean-room checks + 1-pass
      :class:`CompartmentalizedReview` + :class:`RiskPolicy` Green Lane checkpoint.
    - **Release** (when ``forge`` is set): PR creation with quality check evidence.

    Swap or compose methodologies across stations with ``methodologies=`` using
    :class:`SoftwareMethodologies` packs combined via ``|`` (e.g.
    ``superpowers() | compound()``, ``spec_kit(constitution=...)``, ``bug_fix()``,
    ``rigorous()``, or ``bare()`` to remove every methodology), or override any station
    directly via ``design=``, ``build=``, ``quality=``, and ``release=``.

    It is a :class:`Factory`, so ``run_sync``, ``resume_sync``, ``intake`` and ``agents()``
    work unchanged.
    """

    def __init__(
        self,
        model: Model | str = _UNSET,
        *,
        workspace: AbstractCapability[Any] | None = None,
        methodologies: SoftwareMethodologies | None = None,
        checks: Sequence[tuple[str, str]] = (),
        repo_path: str | Path | None = None,
        clean_room_runner: CleanRoomRunner | None = None,
        holdout: HoldoutVerification | Sequence[HoldoutScenario] | None = None,
        forge: Forge | None = None,
        base_branch: str = "main",
        stacked_prs: StackedPRs | None = None,
        ci_healer: CIHealer | None = None,
        risk_policy: RiskPolicy | None = None,
        design: Station[str, Design] | None = None,
        build: Station[Any, BuildBundle] | None = None,
        quality: Station[Any, QualityReport] | None = None,
        release: Station[Any, ReleaseReport] | None = None,
        repairs: int = 2,
        accept: Accept | None = None,
    ) -> None:
        resolved_model = _resolve_model(model)

        if methodologies is not None and not isinstance(methodologies, SoftwareMethodologies):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise FactoryDefinitionError(
                "factory 'software'",
                [
                    f"methodologies must be a SoftwareMethodologies pack, not {methodologies!r}; "
                    "use bare(), superpowers(), spec_kit(), compound(), bug_fix(), rigorous(), "
                    "or SoftwareMethodologies(...)"
                ],
            )

        pack = (
            default_methodologies(checks=checks, model=resolved_model)
            if methodologies is None
            else methodologies.with_checks(checks)
        )
        effective_risk_policy = risk_policy or pack.risk_policy or RiskPolicy()

        if design is None:
            design = design_station(
                resolved_model,
                method=None,
                methods=pack.design,
                workspace=workspace,
            )

        if build is None and workspace is not None:
            build = build_station(
                resolved_model,
                workspace=workspace,
                methods=pack.build,
            )

        if quality is not None and build is None:
            raise FactoryDefinitionError(
                "factory 'software'",
                ["quality requires a build station so Quality receives a BuildBundle"],
            )

        if quality is None and build is not None:
            has_review = any(isinstance(m, CompartmentalizedReview) for m in pack.quality)
            resolved_repo_path = repo_path if repo_path is not None else _infer_repo_path(workspace)
            quality_kwargs: dict[str, Any] = {
                "repo_path": resolved_repo_path,
                "checks": checks,
                "clean_room_runner": clean_room_runner,
                "methods": pack.quality,
                "holdout": holdout,
                "risk_policy": effective_risk_policy,
            }
            if not has_review:
                quality_kwargs["review"] = False
            quality = quality_station(resolved_model, **quality_kwargs)

        if release is not None and quality is None:
            raise FactoryDefinitionError(
                "factory 'software'",
                ["release requires a quality station so Release receives a QualityReport"],
            )

        if release is None and forge is not None:
            if quality is None:
                raise FactoryDefinitionError(
                    "factory 'software'",
                    ["forge requires a workspace so Build, Quality, and Release can be wired"],
                )
            release = release_station(
                forge=forge,
                model=resolved_model if pack.release else None,
                methods=pack.release,
                base_branch=base_branch,
                stacked_prs=stacked_prs,
                ci_healer=ci_healer,
            )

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
