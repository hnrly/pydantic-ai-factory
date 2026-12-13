"""The software factory: a mission in, an approved design out. More stations follow."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from pydantic_ai_factory import Factory, FactoryDefinitionError, Rework, Station
from pydantic_ai_factory.factory import Accept

from ._build import BuildBundle
from ._design import Design
from ._quality import QualityReport
from ._station import design_station


@dataclass(frozen=True, init=False, eq=False, kw_only=True)
class SoftwareFactory(Factory):
    """A ready-made factory for building software: Design, Build, and Quality.

    Run it with a mission, or a string that becomes one. ``design`` is its Design
    station; by default :func:`design_station` ``(model)``, where a designer agent drafts a
    :class:`Design` under :func:`design_review`, Elephant Goldfish tuned for software
    designs. A design a builder could not follow, such as one with open questions or an
    acceptance criterion no check proves, fails :func:`design_is_buildable` and is sent
    back to the designer up to ``repairs`` times; after that a person decides. A design
    that passes waits for a person to approve it. Before drafting, or during review, the
    designer may ask you questions with :class:`~pydantic_ai_factory.AskPerson`.

    Pass ``build=build_station(model, workspace=...)`` to wire the Build station after
    Design so an approved :class:`Design` flows straight into an immutable
    :class:`BuildBundle`. Pass ``quality=quality_station(model, ...)`` alongside ``build``
    to verify each :class:`BuildBundle` in parallel (clean-room tests, compartmentalized
    review, holdout scenarios, and a risk-gated Green Lane checkpoint), with bounded
    rework back to Build on failure.

    ``workspace``, a capability that supplies one such as ``LocalWorkspace(path)``, is the
    code the design is grounded in, read-only. It is passed to the Design station this
    factory builds; a ``design`` you pass keeps the workspace you gave it.

    It is a :class:`Factory`, so everything a factory does, such as ``run_sync``,
    ``resume_sync``, ``intake`` and ``agents()``, works on it unchanged.
    """

    def __init__(
        self,
        model: Model | str,
        *,
        workspace: AbstractCapability[Any] | None = None,
        design: Station[str, Design] | None = None,
        build: Station[Any, BuildBundle] | None = None,
        quality: Station[Any, QualityReport] | None = None,
        repairs: int = 2,
        accept: Accept | None = None,
    ) -> None:
        if not isinstance(model, (Model, str)) or not model:  # pyright: ignore[reportUnnecessaryIsInstance]
            raise FactoryDefinitionError(
                "factory 'software'",
                ["give it a model, such as SoftwareFactory('anthropic:claude-opus-5-5')"],
            )
        if quality is not None and build is None:
            raise FactoryDefinitionError(
                "factory 'software'",
                ["quality requires a build station so Quality receives a BuildBundle"],
            )
        if design is None:
            design = design_station(model, workspace=workspace)
        stations: list[Station[Any, Any]] = [design]
        rework = [Rework(design, limit=repairs, on_limit="escalate")]
        if build is not None:
            stations.append(build)
            rework.append(Rework(build, limit=repairs, on_limit="escalate"))
        if quality is not None:
            stations.append(quality)
            rework.append(Rework(quality, to=build, limit=repairs, on_limit="escalate"))
        super().__init__(
            "software",
            stations,
            rework=rework,
            accept=accept,
            version="2",
        )
