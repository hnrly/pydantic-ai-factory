"""Composable methodology packs for :class:`SoftwareFactory`.

Packs are frozen :class:`SoftwareMethodologies` values that combine with ``|``::

    from pydantic_ai_factory_software import (
        SoftwareFactory,
        compound,
        spec_kit,
        superpowers,
    )

    factory = SoftwareFactory(
        "anthropic:claude-opus-5-5",
        workspace=ws,
        methodologies=superpowers() | compound(),
    )
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import FactoryDefinitionError, Methodology
from pydantic_ai_factory.methodologies import (
    CompartmentalizedReview,
    CompoundLearning,
    ElephantGoldfish,
    HoldoutScenario,
    HoldoutVerification,
    ReviewStage,
    VerificationBeforeCompletion,
)

from ._design import render_markdown
from ._quality import RiskPolicy
from ._station import DESIGN_GOLDFISH, design_review
from .methodologies import (
    CodeSimplification,
    InnerLoopValidation,
    SpecDriven,
    SystematicDebugging,
    TestDriven,
    ValidationCheck,
)

METHODOLOGY_PACK_NAMES: tuple[str, ...] = (
    "default",
    "bare",
    "superpowers",
    "spec-kit",
    "compound",
    "bug-fix",
    "rigorous",
)
"""Named methodology packs accepted by the CLI ``--methodology`` flag."""


def _capability_key(capability: AbstractCapability[Any]) -> tuple[str, str] | None:
    if isinstance(capability, Methodology):
        return ("methodology", capability.name)
    cap_id = getattr(capability, "id", None)
    if isinstance(cap_id, str) and cap_id:
        return ("capability", cap_id)
    return None


def _merge_capabilities(
    left: tuple[AbstractCapability[Any], ...],
    right: tuple[AbstractCapability[Any], ...],
) -> tuple[AbstractCapability[Any], ...]:
    """Combine two capability tuples; matching right-hand methodologies replace left-hand ones."""
    merged: list[AbstractCapability[Any]] = list(left)
    index_by_key: dict[tuple[str, str], int] = {}
    for idx, cap in enumerate(merged):
        key = _capability_key(cap)
        if key is not None:
            index_by_key[key] = idx
    for cap in right:
        key = _capability_key(cap)
        if key is not None and key in index_by_key:
            merged[index_by_key[key]] = cap
        else:
            if key is not None:
                index_by_key[key] = len(merged)
            merged.append(cap)
    return tuple(merged)


def _validation_from_checks(checks: Sequence[tuple[str, str]]) -> InnerLoopValidation:
    if not checks:
        return InnerLoopValidation()
    return InnerLoopValidation(
        checks=tuple(ValidationCheck(name=name, command=cmd) for name, cmd in checks)
    )


def _single_pass_review(
    *,
    model: Model | str | None = None,
    stage_name: str = "general",
    focus: str = "Check correctness, edge cases, security, and regressions in the diff.",
) -> CompartmentalizedReview:
    return CompartmentalizedReview(
        model=model,
        stages=(ReviewStage(stage_name, focus),),
    )


@dataclass(frozen=True)
class SoftwareMethodologies:
    """Frozen, ``|``-composable methodology pack across Design, Build, Quality, and Release.

    Combine packs with ``|`` (right-hand side extends each station and wins on duplicate
    methodology names or ``risk_policy``)::

        pack = superpowers() | compound()
    """

    design: tuple[AbstractCapability[Any], ...] = ()
    build: tuple[AbstractCapability[Any], ...] = ()
    quality: tuple[AbstractCapability[Any], ...] = ()
    release: tuple[AbstractCapability[Any], ...] = ()
    risk_policy: RiskPolicy | None = None

    def __post_init__(self) -> None:
        problems: list[str] = []
        for slot in ("design", "build", "quality", "release"):
            items = getattr(self, slot)
            for item in items:
                if not isinstance(item, AbstractCapability):  # pyright: ignore[reportUnnecessaryIsInstance]
                    problems.append(f"{slot} entry {item!r} is not an AbstractCapability instance")
        if self.risk_policy is not None and not isinstance(self.risk_policy, RiskPolicy):  # pyright: ignore[reportUnnecessaryIsInstance]
            problems.append(f"risk_policy must be a RiskPolicy or None, not {self.risk_policy!r}")
        if problems:
            raise FactoryDefinitionError("SoftwareMethodologies", problems)

    def __or__(self, other: SoftwareMethodologies) -> SoftwareMethodologies:
        if not isinstance(other, SoftwareMethodologies):  # pyright: ignore[reportUnnecessaryIsInstance]
            return NotImplemented
        return SoftwareMethodologies(
            design=_merge_capabilities(self.design, other.design),
            build=_merge_capabilities(self.build, other.build),
            quality=_merge_capabilities(self.quality, other.quality),
            release=_merge_capabilities(self.release, other.release),
            risk_policy=other.risk_policy if other.risk_policy is not None else self.risk_policy,
        )

    def with_checks(self, checks: Sequence[tuple[str, str]]) -> SoftwareMethodologies:
        """Populate any empty :class:`InnerLoopValidation` in ``build`` with ``checks``."""
        if not checks:
            return self
        validation_checks = tuple(ValidationCheck(name=name, command=cmd) for name, cmd in checks)
        updated: list[AbstractCapability[Any]] = []
        changed = False
        for item in self.build:
            if isinstance(item, InnerLoopValidation) and not item.checks:
                updated.append(replace(item, checks=validation_checks))
                changed = True
            else:
                updated.append(item)
        if not changed:
            return self
        return replace(self, build=tuple(updated))


def bare() -> SoftwareMethodologies:
    """Empty methodology pack: zero methodologies on every station."""
    return SoftwareMethodologies()


def default_methodologies(
    *,
    checks: Sequence[tuple[str, str]] = (),
    model: Model | str | None = None,
) -> SoftwareMethodologies:
    """Fast, high-signal lightweight default for :class:`SoftwareFactory`.

    - **Design**: grounded designer with no forced 4-round Elephant Goldfish.
    - **Build**: :class:`InnerLoopValidation` + :class:`VerificationBeforeCompletion`.
    - **Quality**: clean-room checks + 1-pass :class:`CompartmentalizedReview` +
      default :class:`RiskPolicy` Green Lane checkpoint.
    - **Release**: PR creation with check evidence (no extra methodology overhead).
    """
    return SoftwareMethodologies(
        design=(),
        build=(
            _validation_from_checks(checks),
            VerificationBeforeCompletion(),
        ),
        quality=(_single_pass_review(model=model),),
        release=(),
        risk_policy=RiskPolicy(),
    )


def superpowers(
    *,
    checks: Sequence[tuple[str, str]] = (),
    model: Model | str | None = None,
) -> SoftwareMethodologies:
    """Superpowers-inspired pack: TDD, systematic debugging, fresh verification, 3-stage review."""
    return SoftwareMethodologies(
        design=(
            ElephantGoldfish(
                goldfish=DESIGN_GOLDFISH,
                rounds=2,
                clean_rounds=1,
                settle_contests=True,
                to_text=render_markdown,
                model=model,
            ),
        ),
        build=(
            _validation_from_checks(checks),
            TestDriven(),
            SystematicDebugging(),
            VerificationBeforeCompletion(),
        ),
        quality=(CompartmentalizedReview(model=model),),
        release=(),
    )


def spec_kit(
    *,
    constitution: str | Path | Sequence[str] = (),
    delta_mode: bool = False,
    checks: Sequence[tuple[str, str]] = (),
    model: Model | str | None = None,
) -> SoftwareMethodologies:
    """Spec Kit / OpenSpec pack: constitution-checked :class:`SpecDriven` build + review."""
    return SoftwareMethodologies(
        design=(
            ElephantGoldfish(
                goldfish=DESIGN_GOLDFISH,
                rounds=2,
                clean_rounds=1,
                settle_contests=True,
                to_text=render_markdown,
                model=model,
            ),
        ),
        build=(
            _validation_from_checks(checks),
            SpecDriven(constitution=constitution, delta_mode=delta_mode),
            VerificationBeforeCompletion(),
        ),
        quality=(CompartmentalizedReview(model=model),),
        release=(),
    )


def compound(
    *,
    lessons_dir: str | Path | None = None,
) -> SoftwareMethodologies:
    """Compound Engineering pack: post-edit simplification + structured lesson capture."""
    return SoftwareMethodologies(
        design=(),
        build=(
            CodeSimplification(),
            VerificationBeforeCompletion(),
        ),
        quality=(CompoundLearning(lessons_dir=lessons_dir),),
        release=(),
    )


def bug_fix(
    *,
    checks: Sequence[tuple[str, str]] = (),
    model: Model | str | None = None,
) -> SoftwareMethodologies:
    """Bug-fix pack: root-cause :class:`SystematicDebugging` + focused regression review."""
    return SoftwareMethodologies(
        design=(),
        build=(
            SystematicDebugging(),
            _validation_from_checks(checks),
            VerificationBeforeCompletion(),
        ),
        quality=(
            _single_pass_review(
                model=model,
                stage_name="regression",
                focus=(
                    "Verify root-cause fix, regression test coverage, and absence of side effects."
                ),
            ),
        ),
        release=(),
        risk_policy=RiskPolicy(green_lane_threshold=0.5),
    )


def rigorous(
    *,
    checks: Sequence[tuple[str, str]] = (),
    holdout: HoldoutVerification | Sequence[HoldoutScenario] | None = None,
    model: Model | str | None = None,
) -> SoftwareMethodologies:
    """High-rigour pack: full 4-round Elephant Goldfish, TDD + SpecDriven + simplification."""
    quality_methods: list[AbstractCapability[Any]] = [CompartmentalizedReview(model=model)]
    if isinstance(holdout, HoldoutVerification):
        quality_methods.append(holdout)
    elif holdout is not None:
        scenarios = tuple(holdout)
        if scenarios:
            quality_methods.append(HoldoutVerification(scenarios=scenarios))
    return SoftwareMethodologies(
        design=(design_review(model=model),),
        build=(
            _validation_from_checks(checks),
            TestDriven(),
            SpecDriven(),
            CodeSimplification(),
            VerificationBeforeCompletion(),
        ),
        quality=tuple(quality_methods),
        release=(),
        risk_policy=RiskPolicy(green_lane_threshold=0.2),
    )


def resolve_methodology_pack(
    spec: str,
    *,
    checks: Sequence[tuple[str, str]] = (),
    model: Model | str | None = None,
) -> SoftwareMethodologies:
    """Resolve a CLI methodology expression such as ``'superpowers+compound'`` or ``'bare'``.

    Names may be joined with ``+``, ``|``, or ``,`` and composed left-to-right with ``|``.
    """
    parts = [
        part.strip().lower().replace("_", "-") for part in re.split(r"[+|,]", spec) if part.strip()
    ]
    if not parts:
        raise FactoryDefinitionError(
            "methodology",
            [f"empty methodology expression; choose from {', '.join(METHODOLOGY_PACK_NAMES)}"],
        )
    builders: dict[str, Any] = {
        "default": lambda: default_methodologies(checks=checks, model=model),
        "bare": bare,
        "superpowers": lambda: superpowers(checks=checks, model=model),
        "spec-kit": lambda: spec_kit(checks=checks, model=model),
        "compound": compound,
        "bug-fix": lambda: bug_fix(checks=checks, model=model),
        "rigorous": lambda: rigorous(checks=checks, model=model),
    }
    resolved: list[SoftwareMethodologies] = []
    for name in parts:
        builder = builders.get(name)
        if builder is None:
            raise FactoryDefinitionError(
                "methodology",
                [f"unknown methodology {name!r}; choose from {', '.join(METHODOLOGY_PACK_NAMES)}"],
            )
        resolved.append(builder())
    pack = resolved[0]
    for next_pack in resolved[1:]:
        pack = pack | next_pack
    return pack


__all__ = [
    "METHODOLOGY_PACK_NAMES",
    "SoftwareMethodologies",
    "bare",
    "bug_fix",
    "compound",
    "default_methodologies",
    "resolve_methodology_pack",
    "rigorous",
    "spec_kit",
    "superpowers",
]
