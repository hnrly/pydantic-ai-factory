---
title: Investment memo
description: A diligence factory that runs market and financial diligence in parallel, then has fresh reviewers challenge the memo before an investment committee signs it off.
---

# Investment memo

This example turns a startup pitch into an investment memo. Market and financial diligence run as two parallel [stations](../stations.md), and a third station writes the memo from both.

The memo agent uses [Elephant Goldfish](../elephant-goldfish.md): fresh reviewers with no memory of the writing challenge each draft. [Verification before completion](../verification-before-completion.md) asks for fresh evidence before the memo is done. A memo that backs a cheque of $1M or more waits for the investment committee to [approve](../approvals.md) it.

## Run it

The example's test runs it offline, on a scripted model:

```bash
uv run pytest tests/test_non_software_examples.py -k investment_memo
```

## How it works

This excerpt is the memo agent and its reviewers:

```python test="skip"
memo_goldfish = (
    Goldfish(
        "skeptic",
        "critique",
        "Challenge unit economics, TAM claims, and unverified growth.",
    ),
    Goldfish(
        "operator",
        "readiness",
        "Challenge go-to-market execution and hiring risks.",
    ),
)
memo_agent = Agent(
    model,
    name="memo_partner",
    output_type=InvestmentMemo,
    instructions="Synthesise diligence tracks into a concise partner investment memo.",
    capabilities=[
        _diligence_skills(),
        ElephantGoldfish(
            goldfish=memo_goldfish,
            rounds=2,
            clean_rounds=1,
            model=reviewer_model or model,
        ),
        VerificationBeforeCompletion(require_verification=require_verification),
    ],
)
```

Each `Goldfish` is one reviewer, with a name, the stage it reads at and its job. Reviewers can run on a different model from the writer.

This excerpt is the memo station's approval rule:

```python test="skip"
approval=Checkpoint(
    when=lambda out, _ev: (
        out.payload.check_size_usd >= 1_000_000 and out.payload.conviction != "pass"
    ),
    approvers=("investment-committee",),
    reason="Checks of $1M+ require Investment Committee sign-off.",
),
```

A memo that passes on the deal needs no sign-off. The memo station also has a plain-code [gate](../gates.md), `memo_is_grounded`, which fails a positive memo with no verified metrics.

`Parallel("diligence", [market_diligence, financial_diligence])` runs both diligence stations at once. `accept_deal_pitch` turns a `DealPitch` [signal](../goals.md#signals) into a goal and declines anything else.

See the folder on GitHub: [examples/investment-memo-factory](https://github.com/hnrly/pydantic-ai-factory/tree/main/examples/investment-memo-factory).
