# pydantic-ai-factory-evals

The evaluation framework for [Pydantic AI Factory](https://github.com/hnrly/pydantic-ai-factory), built on Pydantic Evals.

This package measures factories, individual stations, and external baselines (such as Claude Code) through a uniform port contract with simulated stakeholders, Docker sandboxes, deterministic fact grading, and checklist judges. It depends on the generic core, `pydantic-ai-factory`. The core never depends on it, and a check in CI enforces that.

See [Measuring factories and stations](https://github.com/hnrly/pydantic-ai-factory/blob/main/docs/evals.md) for the full guide.
