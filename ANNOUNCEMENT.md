# freehand-ab-harness v0.1.0 (draft announcement)

Level Up World LLC is releasing freehand-ab-harness v0.1.0, an offline toolkit for deciding, per model, whether a minimal agent harness is a good fit.

Inspired by the Freehand paper (arXiv:2612.02442) and Microsoft's MIT-licensed FreeHand repository, it provides three guarded primitives: a shell behind a fail-closed command policy and workspace jail, a scoped and secret-redacting memory store, and a usage meter with hard token, dollar, step and time caps. A paired A/B runner compares a minimal harness with a structured one on the same tasks and seeds, reports task-clustered bootstrap confidence intervals, and flags suspected regressions on weaker model tiers.

This release is standard-library Python, dry-run only, with no network calls, no LLM calls and no spend. Its 125 unit tests pass. In a synthetic simulation of 13 tasks, the runner recommended the minimal harness for the frontier profile (+6.54 pp, 69.1% lower simulated cost) and kept the structured harness for the weaker profile (-3.85 pp, flagged as a suspected regression). These figures come from illustrative simulator settings and are not evidence about any real model or about the paper.

The command policy is not an OS sandbox. MIT licensed.
