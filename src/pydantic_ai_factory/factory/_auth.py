"""Actor identity and authorization policy for factory actions and checkpoints."""

from __future__ import annotations

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from ..contracts import FactoryError

if TYPE_CHECKING:
    from ._runner import Run

AuthAction = Literal["start", "answer", "restart"]
"""An interactive action a person can take on a factory or run."""


class UnauthorizedAnswerError(FactoryError):
    """An actor tried to answer a checkpoint or perform an action they are not authorized for."""

    def __init__(
        self,
        actor: Actor,
        *,
        action: AuthAction = "answer",
        run_id: str | None = None,
        station: str | None = None,
        approvers: Sequence[str] = (),
        reason: str | None = None,
    ) -> None:
        self.actor = actor
        self.action = action
        self.run_id = run_id
        self.station = station
        self.approvers = tuple(approvers)
        if reason is not None:
            message = reason
        elif self.approvers:
            allowed = ", ".join(self.approvers)
            where = f" at station {station!r}" if station else ""
            message = (
                f"actor {actor.id!r} is not authorized to {action}{where}; "
                f"requires one of: {allowed}"
            )
        else:
            message = f"actor {actor.id!r} is not authorized to {action}"
        super().__init__(message)


@dataclass(frozen=True)
class Actor:
    """An authenticated (or identified) caller with optional role memberships.

    ``id`` is the person or service identifier (for example an email or username).
    ``roles`` lists the caller's role names (for example ``("reviewer", "security")``).
    """

    id: str
    roles: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        cleaned_id = self.id.strip()
        if not cleaned_id:
            raise ValueError("actor id must not be blank")
        object.__setattr__(self, "id", cleaned_id)
        cleaned_roles = tuple(role.strip() for role in self.roles if role.strip())
        object.__setattr__(self, "roles", cleaned_roles)

    def matches(self, approvers: Sequence[str]) -> bool:
        """Return whether this actor matches any entry in ``approvers``.

        An entry matches if it equals ``self.id``, equals one of ``self.roles``,
        or has the form ``"role:<name>"`` / ``"user:<id>"`` matching the actor.
        """
        role_set = set(self.roles)
        for entry in approvers:
            token = entry.strip()
            if not token:
                continue
            if token == self.id or token in role_set:
                return True
            if token.startswith("role:") and token[5:] in role_set:
                return True
            if token.startswith("user:") and token[5:] == self.id:
                return True
        return False


@runtime_checkable
class Authorizer(Protocol):
    """Policy deciding whether an :class:`Actor` may perform an action on a factory."""

    def authorize(
        self,
        actor: Actor,
        action: AuthAction,
        run: Run | None = None,
        *,
        approvers: tuple[str, ...] = (),
    ) -> bool | Awaitable[bool]:
        """Return ``True`` if ``actor`` is allowed to perform ``action``."""
        ...


@dataclass(frozen=True)
class CheckpointAuthorizer:
    """Default :class:`Authorizer` enforcing ``Checkpoint(approvers=...)``.

    - On ``"answer"``: when ``approvers`` is non-empty, ``actor.matches(approvers)`` must
      be ``True`` (unless ``actor`` holds a role in ``admin_roles``). When ``approvers``
      is empty, the answer is allowed if ``allow_open`` is ``True``.
    - On ``"start"`` / ``"restart"``: allowed when ``allowed_starters`` is empty or
      ``actor.matches(allowed_starters)`` (or ``actor`` holds an admin role).
    """

    allowed_starters: tuple[str, ...] = ()
    admin_roles: tuple[str, ...] = ()
    allow_open: bool = True

    def authorize(
        self,
        actor: Actor,
        action: AuthAction,
        run: Run | None = None,
        *,
        approvers: tuple[str, ...] = (),
    ) -> bool:
        if self.admin_roles and any(role in self.admin_roles for role in actor.roles):
            return True
        if action == "answer":
            if not approvers:
                return self.allow_open
            return actor.matches(approvers)
        if not self.allowed_starters:
            return True
        return actor.matches(self.allowed_starters)
