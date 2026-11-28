# ADR-0002: Pipelines compiled from an intent

**Status:** Accepted
**Date:** 2026-11-20
**Note:** the original file was lost before it was committed; this is a rewrite of
the accepted decision, describing the code as it stands.

## Context

Ducta does not want to compete with existing Spark pipeline frameworks
(Spark Declarative Pipelines, dbt, Kedro). Asking a model to write pipeline YAML
is already commonplace and proves nothing about the result. What is missing is a
way for a data engineer to say **what** a dataset must be, let a model write
**how** once, and have the tool **prove** the result without a model, with that
proof travelling with every run.

Constraints:

- the user is a data engineer, not an analyst without code;
- no model at run time: runs execute ordinary, reviewable, committed code;
- real data rows never reach a model;
- the core keeps working with no AI installed or configured.

## Decision

An **intent** (`intents/<name>.intent.yaml`) declares one dataset: `want` (free
text, the only part a model reads), `from` (catalog inputs), `produces` (a catalog
dataset), `grain`, typed `columns` with `not_null`/`min`/`max`/`tolerance`,
quality `rules`, and `examples` (rows in, exact rows out).

1. `ducta compile <name>` asks the model for **the body of one function**. Ducta
   writes the pipeline YAML and its derived quality checks itself, the same way
   every time.
2. Each attempt is **proved without a model** in a child process over a scratch
   copy of the project: static validation, every example (order-free comparison,
   exact except per-column `tolerance`, types checked), and the rules on a
   sample of the real inputs when they exist locally. A failed example goes back
   to the model with its rows (written by the engineer); a rule failing on real
   data goes back by name only.
3. Applying a proved draft writes `intents/<name>.lock.json`: hashes of the
   intent, of each generated file and of each input's catalog entry, plus the
   compiler (model, prompt version, attempts) and who edited the code last.
4. `ducta start` checks the lock before running (`ducta.intent.guard`): a
   stale lock (intent changed, code edited without re-proof, source changed) is a
   warning in dev and refuses to run (exit 2) in a protected environment. A
   pipeline without an intent is unaffected.
5. The certificate (schema 1.12) carries `compiled_from`: intent, lock, compiler
   and whether the code still matches the lock.
6. The code belongs to the engineer: edit it, then `ducta compile --verify` proves
   it again with no model and records `edited_by: human`.

Decisions taken with the proposal:

- **B.** No new MLOps or streaming-UI features while this direction is built.
- **C.** Examples ignore row order; comparison is exact except `tolerance`.
- **D.** Stale lock: warning in dev, exit 2 in protected environments.
- **E.** Rules also run on a local sample of the real inputs; if none exists the
  lock records `sample: skipped`.

Scope v1: batch only, one intent → one node → one dataset.

## Where the code lives

The parts that never call a model — `spec`, `render`, `verify`, `lock`, `guard` —
are in `src/ducta/intent/`, part of the engine: nothing there imports the AI layer
or an HTTP client (`tests/test_architecture.py`). The core imports only
`ducta.intent.guard`, lazily, from `core/executors/facade.py`. The parts that call
a model — `compile` and `draft` — are in `src/ducta/ai/intent/`.

## Options considered

| Option | Verdict |
|---|---|
| AI writes YAML+code on request (`ai new`) | Commodity; proof depends on the prompt, not on a contract |
| AI at run time (agentic pipeline) | Rejected: not reproducible, cost per run, rows reach the model |
| **Intent → compile once → prove without a model** | Chosen: the contract is the source of truth, the proof is deterministic and recorded |

## Consequences

- Easier: reviewing what a dataset must be (the intent), trusting generated code
  (it is proved and locked), auditing (certificate → intent → model → evidence).
- Harder: intents with several nodes are not covered (streaming and ML features
  are, since scope v2); other AI tools
  must not edit a compiled intent's files (they refuse, see `owned_paths`).
- Target: at least 8/10 on the intent eval cases with a local model.

## Amendments

- 2026-11-20: code moved from `src/ducta/intent` to `src/ducta/ai/intent` (one
  home for AI adoption).
- 2026-11-26: scope v2 — `type: streaming | ml` besides batch, still one intent →
  one node → one dataset. Streaming: the first `from` is the stream, the rest
  lookups; the model writes a `(df, params)` transform; examples are proved through
  a real micro-batch (`availableNow`, memory sink), so what a streaming query
  refuses fails the proof. ML: feature engineering only (training depends on the
  model, so its rows cannot be stated). Hybrid: by composition (a batch intent + a
  streaming one looking up its table; Ducta writes `depends_on`), not a type.
- 2026-11-26: freeze. No new draft kinds, intent types or AI screens until every
  eval case is measured with the current prompts (on 2026-11-26 only 5 of 23 were;
  the 8/10 target rested on 2 intent cases). The 8/10 target is measured on all
  the intent cases, and a case whose prompt changed counts as unmeasured until it
  runs again (`ducta ai eval --compare` flags the change).
- 2026-11-27: the model-free parts (`spec`, `render`, `verify`, `lock`, `guard`)
  back to `src/ducta/intent`, so the run guard and the certificate's
  `compiled_from` never depend on the AI layer, which moves to ducta_ai.
