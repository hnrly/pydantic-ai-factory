"""Helpers the tests share: calling the board's API as a person would."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

GOAL = "A to-do list web page where I can add tasks and tick them off."
REVIEWER = {"X-Factory-Name": "Reviewer"}


def start(client: TestClient, goal: str = GOAL) -> str:
    """Start a goal through the API, as the reviewer, and return its run's id."""
    response = client.post("/api/runs", json={"goal": goal}, headers=REVIEWER)
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def run(client: TestClient, run_id: str) -> dict[str, Any]:
    """One card in full, as the run page reads it."""
    response = client.get(f"/api/runs/{run_id}")
    assert response.status_code == 200, response.text
    return response.json()


def answer(client: TestClient, run_id: str, kind: str, **body: object) -> int:
    """Answer a run through the API, as the reviewer, at its current revision. Return the status."""
    revision = run(client, run_id)["revision"]
    response = client.post(
        f"/api/runs/{run_id}/answer",
        json={"kind": kind, "revision": revision, **body},
        headers=REVIEWER,
    )
    return response.status_code


def column(client: TestClient, run_id: str) -> str | None:
    """The column the board shows the run's card in: goals, a station's name, done or stopped."""
    for card in client.get("/api/board").json()["cards"]:
        if card["run_id"] == run_id:
            return card["station"] if card["column"] == "station" else card["column"]
    return None
