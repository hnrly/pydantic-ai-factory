"""Scripted models for the documentation samples.

The samples name a real model, as a reader would write them. The test suite never calls
one: while a sample runs, every agent built with :data:`SAMPLE_MODEL` gets a scripted
model instead, which gives the replies listed for that page and that agent's name. So
the samples run with no key and always print the same thing.

Goldfish are agents too. Elephant Goldfish builds each one with no model of its own,
named ``goldfish-<name>``, and runs it on the author's model. While a sample runs, an
agent built with no model whose name is in the page's script gets its own scripted model
instead, so each goldfish gives its own replies, as a dict of its findings.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from asking import ASK, ask, asked
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

SAMPLE_MODEL = "anthropic:claude-opus-5-5"

Reply = (
    str | dict[str, Any] | ModelResponse | Callable[[list[ModelMessage], AgentInfo], ModelResponse]
)
"""Text, a structured output's arguments, a whole response, or a function that builds one."""

Script = Mapping[str, Sequence[Reply]]
"""The replies each agent gives in turn, by the agent's name. The last one repeats."""

FALLBACK = "Done."


def scripted_model(replies: Sequence[Reply]) -> FunctionModel:
    """A model that gives ``replies`` in turn, then repeats the last one.

    It answers streamed requests too, with each reply in one piece, because some
    capabilities, such as Pydantic AI Harness's ``Coder``, stream every run.
    """
    queue = list(replies) or [FALLBACK]

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, ModelResponse):
            return reply
        if callable(reply):
            return reply(messages, info)
        if isinstance(reply, dict) or not info.allow_text_output:
            args = reply if isinstance(reply, dict) else {"response": reply}
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])
        return ModelResponse(parts=[TextPart(reply)])

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        for index, part in enumerate(respond(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }
            else:
                raise TypeError(f"a scripted reply cannot stream a {type(part).__name__}")

    return FunctionModel(respond, stream_function=stream, model_name="scripted")


@contextmanager
def sample_models(script: Script) -> Generator[None]:
    """While open, an agent built with :data:`SAMPLE_MODEL` gets a scripted model."""
    original = Agent.__init__

    def init(self: Agent[Any, Any], model: Any = None, *args: Any, **kwargs: Any) -> None:
        name = kwargs.get("name") or ""
        if model == SAMPLE_MODEL or (model is None and name in script):
            model = scripted_model(script.get(name, ()))
        original(self, model, *args, **kwargs)

    Agent.__init__ = init  # pyright: ignore[reportAttributeAccessIssue]
    try:
        yield
    finally:
        Agent.__init__ = original  # pyright: ignore[reportAttributeAccessIssue]


DESIGN = (
    "One page, index.html. Type a task and press Enter to add it; tick its box to mark it done."
)
DESIGN_WITH_BLANK = DESIGN + " Pressing Enter on a blank task adds nothing."
REVIEW = "The page matches the design. Nothing is wrong."
SCENARIO = "Given an empty list, when I press Enter on a blank task, then nothing is added."
PARAPHRASE = "A one-page to-do list: you type tasks in, and tick them off when they are done."
EXPLAIN_BACK = {
    "problem": "Keeping track of tasks.",
    "who": "One person with tasks to do.",
    "approach": PARAPHRASE,
}
"""How a comprehension goldfish explains the to-do list back."""
BLANK_TASK = {
    "severity": "Major",
    "kind": "gap",
    "issue": "It does not say what happens when you press Enter on a blank task.",
}


def call(tool: str, **args: Any) -> ModelResponse:
    """A response that calls ``tool`` with ``args``."""
    return ModelResponse(parts=[ToolCallPart(tool, args, f"{tool}-1")])


def call_as(call_id: str, tool: str, **args: Any) -> ModelResponse:
    """A response that calls ``tool`` with ``args`` under its own ``call_id``.

    Coder's ``shell`` reuses the result of a call id it has seen, so two runs of one
    command need two ids.
    """
    return ModelResponse(parts=[ToolCallPart(tool, args, call_id)])


def _said(messages: list[ModelMessage]) -> str:
    """Everything the model was sent so far: prompts, tool results and retry prompts."""
    return "\n".join(
        str(getattr(part, "content", ""))
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


def _answered(messages: list[ModelMessage], tool: str) -> bool:
    return any(
        isinstance(part, ToolReturnPart) and part.tool_name == tool
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


def _output(info: AgentInfo, args: dict[str, Any]) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


PAGE = '<h1>To-do list</h1>\n<input placeholder="Add a task">\n<ul></ul>\n'
"""The page the getting-started builder writes. Short, so the printed diff stays short."""

PLAN: dict[str, Any] = {
    "decisions": [
        {
            "topic": "Storage",
            "choice": "The browser's local storage.",
            "reason": "Ticked tasks must survive a reload, and there is no server.",
            "source": "request",
        }
    ],
    "alternatives": [
        {
            "title": "A server with a database",
            "pros": "Tasks could follow a person between devices.",
            "cons": "Something to host and run.",
            "rejected_because": "Sharing between devices is out of scope.",
            "rejected_by": "drafting",
        }
    ],
    "changes": [
        {
            "path": "index.html",
            "action": "create",
            "what": "The page and its script.",
            "why": "The whole app is one page.",
        }
    ],
    "steps": [
        {
            "title": "Write the page",
            "changes": ["index.html"],
            "done_when": "Both acceptance criteria hold in a browser.",
        }
    ],
    "verification": [
        {"kind": "e2e", "check": "Add a task, tick it and reload the page.", "proves": [1, 2]}
    ],
}
"""The plan part of a design: enough for the gate to pass a two-criterion to-do list."""

TODO = {
    "title": "To-do list",
    "summary": "Keep track of tasks in a browser.",
    "behaviour": [
        "Type a task and press Enter to add it.",
        "Tick a task's box to mark it done.",
    ],
    "acceptance_criteria": [
        "A task typed and entered appears in the list.",
        "Ticked tasks stay ticked after a reload.",
    ],
    "non_goals": ["Accounts", "Sharing between devices"],
    **PLAN,
}
BLANK_RULE = "Pressing Enter on a blank task adds nothing."
DELETE_RULE = "Each task has a delete button that removes it."
ONE_FILE_RULE = "Everything is in one file, index.html."
STYLES_RULE = "Its styles sit in index.html too."
BLANK_ISSUE = "The design never says what happens to a blank task."
STYLES = "The design does not say where the styles go."
ONE_FILE = "The goal asks for one file, so there is no separate stylesheet."


def _todo(*rules: str) -> dict[str, Any]:
    return {**TODO, "behaviour": [*TODO["behaviour"], *rules]}


def software_designer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """The software factory's designer, as the pages on it tell the story.

    A goal that keeps to one file draws a readiness finding, which the designer
    contests. Any other goal's first draft misses blank tasks; the revision adds them,
    and a person's request for changes adds a delete button.
    """
    said = _said(messages)
    if "one file" in said.split("\n", 1)[0].lower():
        if _answered(messages, "contest"):
            return _output(info, _todo(BLANK_RULE, ONE_FILE_RULE, STYLES_RULE))
        if "r1-readiness-1" in said:
            return call("contest", finding_id="r1-readiness-1", evidence=ONE_FILE)
        return _output(info, _todo(BLANK_RULE, ONE_FILE_RULE))
    if "A person asked for changes" in said:
        return _output(info, _todo(BLANK_RULE, DELETE_RULE))
    if "Goldfish review" in said:
        return _output(info, _todo(BLANK_RULE))
    return _output(info, TODO)


def _work(messages: list[ModelMessage]) -> str:
    return _said(messages[:1]).lower()


def critique(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Finds the missing blank-task rule, and nothing else."""
    found = (
        []
        if "blank" in _work(messages)
        else [{"severity": "Major", "kind": "gap", "issue": BLANK_ISSUE}]
    )
    return _output(info, {"findings": found})


def readiness(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Asks where the styles go in a one-file page that does not say."""
    work = _work(messages)
    found = "one file" in work and "styles" not in work
    return _output(
        info,
        {
            "findings": [{"severity": "Major", "kind": "decision_left_to_builder", "issue": STYLES}]
            if found
            else []
        },
    )


SOFTWARE: Script = {
    "designer": [software_designer],
    "goldfish-comprehension": [{"explain_back": EXPLAIN_BACK, "findings": []}],
    "goldfish-critique": [critique],
    "goldfish-readiness": [readiness],
}
"""The software factory's agents, for every page that runs it."""


QUESTION = "Should ticked tasks stay after a reload?"


def asking_designer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Asks one question first when it can ask a person, then writes the design."""
    can_ask = any(tool.name == ASK for tool in info.function_tools)
    if can_ask and not _answered(messages, ASK):
        return ask(asked(QUESTION, "Ticks", ("Keep them (Recommended)", "Drop them")))
    return ModelResponse(parts=[TextPart(DESIGN)])


LESSON = {
    "title": "Blank tasks slip through a length check",
    "category": "pitfall",
    "symptom": "A task of only spaces appears in the list.",
    "root_cause": "The form checked len(text) > 0, and spaces have length.",
    "prevention": "Strip the text before checking that it is empty.",
    "tags": ["validation", "forms"],
}
TASKS_TEST = (
    "from tasks import add\n\n\n"
    "def test_a_blank_task_is_not_added():\n"
    "    assert add([], '  ') == []\n"
)
TASKS_BUGGY = "def add(tasks, text):\n    return tasks + [text]\n"
TASKS = "def add(tasks, text):\n    return tasks + [text] if text.strip() else tasks\n"
BUILT = {"summary": "Added tasks.add, which ignores blank tasks."}


def _handoff(summary: str, completed: list[str], remaining: list[str]) -> ModelResponse:
    note = {"summary": summary, "completed": completed, "remaining": remaining}
    return call("record_handoff", handoff={**note, "complete": not remaining})


ADDED_TASK = {
    "criterion": "A task typed and entered appears in the list.",
    "satisfied": True,
    "evidence": "test_adding_a_task_shows_it",
}
KEPT_TICK = {
    "criterion": "Ticked tasks stay ticked after a reload.",
    "satisfied": True,
    "evidence": "test_a_ticked_task_survives_a_reload",
}
"""The spec-driven builder's coverage of the to-do list's two acceptance criteria."""


def _hypothesis(guess: str, probe: str, seen: str, *, confirmed: bool) -> dict[str, Any]:
    return {"hypothesis": guess, "experiment": probe, "observed": seen, "confirmed": confirmed}


CASE_BUG = {
    "reproduction": "uv run pytest tests/test_auth.py::test_refresh_mixed_case_email -q",
    "root_cause": "The lookup key was not lowercased, but the stored key was.",
    "hypotheses": [
        _hypothesis(
            "The token has expired because of clock skew.",
            "Print both times' time zones.",
            "Both are UTC, and the token has five minutes left.",
            confirmed=False,
        ),
        _hypothesis(
            "The lookup key and the stored key differ in case.",
            "Log both keys.",
            "The stored key is lowercase; the lookup key is not.",
            confirmed=True,
        ),
    ],
    "regression_test": "tests/test_auth.py::test_refresh_mixed_case_email",
    "fix_summary": "Lowercase the lookup key.",
}
"""The systematic debugger's report: one rejected guess, then the confirmed cause."""

LOST_TASK = {
    "reproduction": "Save 100 tasks in a loop; about one is lost.",
    "hypotheses": [
        _hypothesis(
            "A race between two saves.", "Save one at a time.", "Still lost.", confirmed=False
        ),
        _hypothesis(
            "The list is full.", "Save into an empty list.", "Still lost.", confirmed=False
        ),
        _hypothesis("The key collides.", "Log every key.", "All unique.", confirmed=False),
    ],
}
"""A debugging report with three rejected guesses and no cause, which escalates."""

TIDIED = {
    "reviewed_files": ["app.js"],
    "changes": [
        {
            "path": "app.js",
            "kind": "flatten_nesting",
            "before_summary": "Three nested ifs in addTask.",
            "after_summary": "Early returns for a blank or duplicate task.",
        }
    ],
    "verification_command": "npm test",
    "verification_passed": True,
}
"""The code simplifier's report: one file, one change, tests passing."""


NOTE = "Release notes: tasks can now be ticked off."
NOTE_WITH_VERSION = "Release notes for version 0.4.0: tasks can now be ticked off."
UNDEFINED_TERM = {
    "severity": "low",
    "category": "clarity",
    "message": "It does not say what ticking a task off does.",
}
NO_VERSION = {
    "severity": "high",
    "category": "team-rule",
    "message": "The note does not name the version.",
}
"""The compartmentalized review page's release note, and what its stages find in it."""


def team_rules_stage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Finds a release note that does not name its version.

    Each review builds its stage agents again, so this reads the work, not a turn count.
    """
    work = _said(messages).split("## Work Under Review", 1)[-1].lower()
    return _output(info, {"findings": [] if "version" in work else [NO_VERSION]})


SUMMARY = "Support tickets fell this week."
SUMMARY_WITH_BOTH = "Support tickets fell from 40 to 31 this week."
"""The holdout verification page's summaries: the first leaves out the figures."""

BROAD_RULE = "Flag every sentence that contains a number."
PRECISE_RULE = "Flag a sentence that gives a number with no source in brackets."
"""The adversarial refinement page's rules: the first also flags sentences that cite one."""

PAGE_TEXT = "Type a task and press Enter to add it."
PAGE_CHECK = {
    "claim": "The page explains how to add a task.",
    "check": "Read the page back.",
    "observed": "The first line says: Type a task and press Enter to add it.",
    "passed": True,
}
"""The verification before completion page's edit, and the check the writer records."""


SCRIPTS: dict[str, Script] = {
    "docs/getting-started.md": {
        "designer": [DESIGN],
        "builder": [call("write_file", path="index.html", content=PAGE), "Built index.html."],
        "reviewer": [
            call("read_file", path="index.html"),
            "The page matches the design: tasks can be added and ticked off. Nothing is wrong.",
        ],
    },
    "docs/factories.md": {
        "designer": [DESIGN, DESIGN_WITH_BLANK],
        "builder": ["Built index.html."],
    },
    "docs/stations.md": {
        "builder": ["Built index.html."],
        "reviewer": [REVIEW],
        "planner": [
            {"title": "To-do list", "steps": ["Write index.html", "Add a box for new tasks"]}
        ],
    },
    "docs/agents.md": {
        "builder": [call("write_file", path="index.html", content=PAGE), "Built index.html."],
        "reviewer": [call("read_file", path="index.html"), REVIEW],
    },
    "docs/gates.md": {"designer": [DESIGN, DESIGN_WITH_BLANK]},
    "docs/approvals.md": {
        "designer": [DESIGN, DESIGN_WITH_BLANK],
        "builder": [call("publish_page", path="index.html"), "Published index.html."],
    },
    "docs/stores.md": {"designer": [DESIGN]},
    "docs/operating.md": {"designer": [asking_designer], "builder": ["Built index.html."]},
    "docs/deploying.md": {"designer": [DESIGN], "builder": ["Built index.html."]},
    "docs/board.md": {
        "drafter": ["# Support queue\n\nTickets fell from 40 to 31 this week."],
        "checker": ["The figures add up."],
    },
    "docs/board-access.md": {},
    "docs/board-queue.md": {},
    "docs/security.md": {},
    "docs/schema-migrations.md": {},
    "docs/goals.md": {"designer": [DESIGN], "builder": ["Built index.html."]},
    "docs/elephant-goldfish.md": {
        "designer": [DESIGN, DESIGN_WITH_BLANK],
        "goldfish-comprehension": [{"explain_back": EXPLAIN_BACK, "findings": []}],
        "goldfish-critique": [{"findings": [BLANK_TASK]}, {"findings": []}],
        "goldfish-readiness": [{"findings": []}],
    },
    "docs/methodologies.md": {
        "goldfish-comprehension": [{"explain_back": EXPLAIN_BACK, "findings": []}],
        "goldfish-critique": [{"findings": [BLANK_TASK]}, {"findings": []}],
        "goldfish-readiness": [{"findings": []}],
        "designer": [
            {"summary": DESIGN, "acceptance_criteria": ["Blank tasks are not added."]},
            {
                "summary": DESIGN_WITH_BLANK,
                "acceptance_criteria": [SCENARIO],
            },
        ],
    },
    "docs/compound-learning.md": {
        "fixer": [call("record_learning", entry=LESSON), "Blank tasks are no longer added."],
    },
    "docs/fresh-context-loop.md": {
        "writer": [
            _handoff("Wrote part 1.", ["Part 1"], ["Part 2"]),
            "Part 1.",
            _handoff("Wrote part 2.", ["Part 1", "Part 2"], []),
            "Parts 1 and 2.",
        ],
        "worker": [_handoff("Wrote add and tick.", ["add", "tick"], []), "Done."],
    },
    "docs/inner-loop-validation.md": {
        "builder": [
            call_as("write-1", "write_file", path="tasks.py", content=TASKS_BUGGY),
            {"summary": "Added tasks.add."},
            call_as("write-2", "write_file", path="tasks.py", content=TASKS),
            BUILT,
        ],
    },
    "docs/test-driven.md": {
        "builder": [
            call_as("write-1", "write_file", path="test_tasks.py", content=TASKS_TEST),
            call_as("shell-1", "shell", command="python -m pytest -q"),
            call_as("write-2", "write_file", path="tasks.py", content=TASKS),
            call_as("shell-2", "shell", command="python -m pytest -q"),
            BUILT,
        ],
    },
    "docs/spec-driven.md": {
        "builder": [
            call("record_spec_coverage", criteria=[ADDED_TASK, {**KEPT_TICK, "satisfied": False}]),
            "Built index.html.",
            call("record_spec_coverage", criteria=[ADDED_TASK, KEPT_TICK]),
            "Built index.html.",
        ],
    },
    "docs/systematic-debugging.md": {
        "debugger": [
            "Patched the comparison.",
            call("record_debugging_report", report=CASE_BUG),
            "Fixed: the lookup key is now lowercased.",
        ],
        "stuck-debugger": [
            call("record_debugging_report", report=LOST_TASK),
            "I could not find the cause.",
        ],
    },
    "docs/code-simplification.md": {
        "simplifier": [
            call("record_simplification_report", report=TIDIED),
            "Simplified app.js.",
        ],
        "late-editor": [
            call("record_simplification_report", report=TIDIED),
            call("edit_file", path="app.js", content="// tidied\n"),
            "Simplified app.js.",
            call("record_simplification_report", report=TIDIED),
            "Simplified app.js.",
        ],
    },
    "docs/compartmentalized-review.md": {
        "writer": [NOTE, NOTE_WITH_VERSION],
        "compartmentalized_review_general": [{"findings": []}],
        "compartmentalized_review_domain_skills": [{"findings": [UNDEFINED_TERM]}],
        "compartmentalized_review_team_rules": [team_rules_stage],
    },
    "docs/holdout-verification.md": {"writer": [SUMMARY, SUMMARY_WITH_BOTH]},
    "docs/adversarial-refinement.md": {"writer": [BROAD_RULE, PRECISE_RULE]},
    "docs/verification-before-completion.md": {
        "writer": [
            call("update_page", text=PAGE_TEXT),
            call("record_verification", checks=[PAGE_CHECK]),
            call("update_page", text=PAGE_TEXT + " Ticked tasks stay ticked."),
            "The page is updated.",
            call("record_verification", checks=[PAGE_CHECK]),
            "The page is updated and checked.",
        ],
    },
    "docs/software-factory.md": SOFTWARE,
    "docs/packs.md": SOFTWARE,
    "docs/design-station.md": SOFTWARE,
    "docs/project/measuring.md": {},
    "docs/evals.md": {},
    "README.md": {
        **SOFTWARE,
        "writer": [
            {
                "headline": "Pydantic AI Factory v0.4.0",
                "summary": "Typed, durable AI factories on Pydantic AI.",
            }
        ],
    },
    "packages/software/README.md": SOFTWARE,
    "packages/evals/README.md": {},
}
