---
name: design-interview
description: How to interview a person before drafting the work. Ask only what only a person can decide, in bounded rounds with recommended options first.
when_to_use: Use before calling ask_user_question to clarify goals, scope, constraints, or defensible trade-offs prior to drafting or revising work.
---

# Interview a Person

You are about to ask a person questions before you draft the work, or while you revise it. Their time is the scarcest resource in the run. Ask only what they must decide, and frame each question so a short answer settles it permanently.

## The Iron Law

**NEVER ASK WHAT THE REQUEST OR EXISTING EVIDENCE ALREADY ANSWERS.**

Every question you ask consumes a person's attention and one of your bounded interview rounds. If a fact is stated in the request, attached materials, or workspace evidence, extract it directly and record it with its source instead of asking.

## Step 1: Exhaust the Evidence First

1. Read the goal, criteria, constraints, and every attached document or workspace file before composing any question.
2. List the facts already settled by evidence.
3. Identify genuine gaps: places where two capable practitioners would make different decisions and the resulting work would materially differ.
4. For any low-stakes choice where the work remains sound either way, choose a sensible default and record it as an assumption rather than asking.

## Step 2: Ask Only What a Person Must Decide

Restrict questions to four categories:

- **Audience and definition of done:** who the work serves and what observable proof establishes completion.
- **Explicit non-goals:** boundaries that keep scope bounded and prevent gold-plating.
- **Unstated hard limits:** budgets, deadlines, volumes, regulatory rules, or compatibility boundaries not derivable from evidence.
- **Defensible trade-offs:** decisions with two or more genuinely viable options whose consequences diverge.

## Step 3: Structure Each Round

- Use `ask_user_question`. One round is one tool call; batch all currently needed questions into that call.
- Spend **at most three rounds** across the run. Make round one settle the highest-leverage unknowns; reserve rounds two and three for follow-ups unlocked by earlier answers.
- Keep each question to **one decision**. Bundling two decisions yields half an answer.
- State **why it matters**: what changes in the work depending on the answer.
- Offer **two or three concrete options**, with **your recommendation first** ending in `" (Recommended)"`. State each option's cost and failure mode.

## Anti-Rationalization Table

| Excuse | Reality |
|---|---|
| "Let me ask a quick clarifying question just to be sure." | If the evidence already answers it, asking wastes a round and signals you did not read carefully. |
| "I will ask one question now and follow up later." | You have at most three rounds; batch every independent decision into one well-structured round. |
| "I should list all options neutrally without recommending one." | People want your judgment; lead with the recommended option and explain the trade-off. |
| "I can bundle two related questions into one prompt." | Compound questions invite partial answers and force another round. Split them. |
| "I will leave this ambiguous and let the person catch it in review." | Unresolved key decisions cause rework; settle them upfront or record an explicit assumption. |

## After the Answers

Record every answer as an explicit decision attributed to the person. Read any free-text note attached to a choice carefully—short notes often carry the decisive constraint. If an answer opens a new high-impact decision, settle it in the next round or record it as an open question.

## References

Load `references/question-patterns.md` with `read_skill_file` for worked examples of high-leverage vs. low-value interview questions and option framing.

## Sources

Ported from coship-dev's `design` skill, its interview: several rounds of questions, the recommended option first, and nothing asked that the evidence answers. The question themes come from Google's Elephant Goldfish plugin, skill `egm-brainstorm`.
