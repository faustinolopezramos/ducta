"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0

``ducta compile``: an intent into code, with a model, proved without one.

The model writes the body of ONE function. Ducta writes the pipeline YAML
itself (:mod:`ducta.ai.intent.render`) and proves every attempt against the
intent in a child process (:func:`ducta.ai.intent.verify.run_verify`): a failed
example goes back to the model with its rows (the engineer wrote those); a
rule that fails on the real sample goes back by name only, never with data.

The result is an ordinary draft (``kind="intent"``). Applying it writes the
files and the lock (:func:`write_lock_for`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ducta.ai.drafts import Attempt, Draft, read_text, text_sha
from ducta.ai.errors import AIConfigError, AIConflictError
from ducta.ai.intent.render import (
    module_rel,
    owned_files,
    render,
    signature,
    with_header,
    with_registration,
)
from ducta.ai.intent.spec import (
    INTENTS_DIR,
    Intent,
    intent_path,
    load_intent,
    project_problems,
)
from ducta.ai.intent.verify import DEFAULT_SAMPLE_ROWS, VerifyResult, run_verify
from ducta.ai.loop import LISTED, Assembled, ParsedAnswer, Scope, run_loop
from ducta.ai.providers import LLMProvider

INTENT_PROMPT = """\
You write ONE Python function that Ducta compiles from an intent: a precise \
description of a dataset, with examples of input rows and the exact output \
rows they must give. Ducta already wrote the pipeline's YAML; you write only \
the module.

Answer with ONE fenced block holding the COMPLETE module, then at most three \
short lines:
```python file=<the module path you are given>
...
```
Rules:
- Define the function with EXACTLY the signature given (same names, same \
order, ending with **kwargs). It returns the DataFrame of the output dataset.
- The examples are the specification: for each example's `given` rows your \
function must return exactly its `expect` rows (row order does not matter).
- Return exactly the columns under `columns`, with those names and types \
(cast them: decimal(12,2), date, bigint...). No other columns.
- Use PySpark (pyspark.sql) unless the project's example function uses \
something else. Private helpers (names starting with _) are fine.
- Pure function: no reads or writes of files or tables, no connections, no \
collect()/toPandas(), no prints, no credentials.
"""

STREAM_INTENT_PROMPT = """\
You write ONE Spark Structured Streaming transform that Ducta compiles from an \
intent: a precise description of a dataset, with examples of input rows and the \
exact output rows a micro-batch must emit. Ducta already wrote the pipeline's \
YAML and registers the transform; you write only the module.

Answer with ONE fenced block holding the COMPLETE module, then at most three \
short lines:
```python file=<the module path you are given>
...
```
Rules:
- Define the function with EXACTLY the signature given: `(df, params)`. `df` is \
the STREAMING DataFrame of the stream; return it transformed (still streaming).
- Each table to look up is in `params`: read it with \
`from ducta.stream import read_lookup` and `read_lookup(df.sparkSession, params["<name>"])`.
- The examples are the specification: Ducta runs each one as a real micro-batch \
(trigger availableNow) and compares the rows emitted with `expect` (order does \
not matter). An aggregation needs a watermark (`withWatermark`) in append mode, \
and then only closed windows are emitted.
- Return exactly the columns under `columns`, with those names and types (cast \
them). No other columns.
- Pure: no reads other than read_lookup, no writes, no writeStream/start, no \
collect()/toPandas(), no prints, no credentials.
"""

#: An ML features intent: the batch rules, and what makes features reproducible.
ML_NOTE = (
    "This node is ML feature engineering (`ml_stage: feature_engineering`): compute the "
    "features deterministically from the inputs — no fitting, no randomness, no split."
)

AGAIN_INTENT = "answer again with the complete module block."


def prompt_for(intent: Intent) -> str:
    """The system prompt of *intent*'s type (batch and ML features share one)."""
    return STREAM_INTENT_PROMPT if intent.is_stream else INTENT_PROMPT


_MAX_FEEDBACK = 8


def _pipe_spec(intent: Intent) -> Any:
    from ducta.ai.agents.architect.blueprint import NodeSpec, PipelineSpec

    # A stream's transform is checked here (stream_problems); the review still runs.
    kind = "stream" if intent.is_stream else "transform"
    node = NodeSpec(
        name=intent.node, kind=kind, inputs=dict(intent.inputs), outputs=[intent.produces]
    )
    return PipelineSpec(
        name=intent.pipeline, requires_dates=intent.requires_dates, nodes={intent.node: node}
    )


def _signature(intent: Intent) -> str:
    return signature(intent)


def stream_problems(source: str, rel: str, intent: Intent) -> List[str]:
    """Why a streaming intent's module is not accepted: its transform's signature."""
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []  # module_problems says so
    fn = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == intent.node), None
    )
    if fn is None:
        return [f"{rel}: `{signature(intent)}` is missing"]
    names = [a.arg for a in [*fn.args.posonlyargs, *fn.args.args]]
    if names[:2] != ["df", "params"]:
        return [f"{rel}: write the signature exactly as `{signature(intent)}`"]
    required = len(fn.args.args) - len(fn.args.defaults)
    if required > 2:
        return [f"{rel}: {intent.node}() takes only (df, params)"]
    return []


def first_message(root: Path, intent: Intent, intent_text: str, rel: str, note: str = "") -> str:
    """What the model is told: the intent as written, the signature, the house style."""
    from ducta.ai.context import build_context

    ctx = build_context(root)
    parts = [
        f"# Intent {intent.name}",
        f"```yaml file={INTENTS_DIR}/{intent.name}.intent.yaml\n{intent_text.rstrip()}\n```",
        f"Write the module `{rel}` with exactly this function:\n## `{_signature(intent)}`",
    ]
    if intent.is_stream:
        param, ds = intent.source
        lines = [f"- `df` is the stream of {ds} (its columns: see the examples' `given` rows)"]
        lines += [
            f'- `params["{p}"]` is the table {d}: read it with '
            f'`read_lookup(df.sparkSession, params["{p}"])`'
            for p, d in intent.lookups.items()
        ]
        lines.append(
            f"- returns the stream of {intent.produces} with exactly the `columns` of the "
            f"intent; the query runs in `{intent.output_mode}` output mode"
        )
        parts.append("\n".join(lines))
    else:
        parts += [
            "\n".join(
                f"- `{param}` receives the dataset {ds} (its columns: see the examples' "
                "`given` rows)"
                for param, ds in intent.inputs.items()
            ),
            f"- returns {intent.produces} with exactly the `columns` of the intent",
        ]
    if intent.ml_stage:
        parts.append(ML_NOTE)
    if intent.requires_dates:
        parts.append("- `start_date` and `end_date` are 'YYYY-MM-DD' strings bounding the run")
    if ctx.example_function:
        parts.append(
            "# Example node function from this project (house style)\n```python\n"
            + ctx.example_function
            + "\n```"
        )
    if note.strip():
        parts.append(f"# Note from the engineer\n{note.strip()}")
    return "\n\n".join(parts)


def feedback(result: VerifyResult) -> List[str]:
    """What the model is told about a failed proof. Real data never leaves as rows."""
    from ducta.redaction import redact_text

    lines: List[str] = [f"Static check: {e}" for e in result.static_errors]
    for ex in result.examples:
        if ex.ok:
            continue
        line = f"Example '{ex.name}' failed: {ex.problem}."
        if ex.missing:
            line += f" Expected rows your function did not return: {ex.missing}."
        if ex.unexpected:
            line += f" Rows it returned that were not expected: {ex.unexpected}."
        lines.append(line)
    lines += [f"Output types: {p}" for p in result.type_problems]
    if result.sample_status == "failed":
        lines.append(
            "On a sample of the real inputs: "
            + redact_text(result.sample_reason.split("\n")[0])[:300]
        )
    rows = sum(result.sample_rows_in.values()) if result.sample_rows_in else 0
    for rule in result.rule_errors:
        lines.append(
            f"The rule `{rule.check}` failed on a sample of the real inputs ({rows} rows); "
            "make the function satisfy it for any data, not only the examples."
        )
    return lines[:_MAX_FEEDBACK]


def intent_assembler(
    root: Path,
    intent: Intent,
    rel: str,
    *,
    env: str,
    sample_rows: int,
    last: Dict[str, Optional[VerifyResult]],
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Callable[[ParsedAnswer], Assembled]:
    from ducta.ai.agents.architect.build import module_problems

    pipe = _pipe_spec(intent)

    def assemble(answer: ParsedAnswer) -> Assembled:
        last["result"] = None
        out = Assembled()
        source = answer.files.get(rel)
        if source is None:
            python = [b for lang, b in answer.unnamed if lang in ("python", "py")]
            python += [t for r, t in answer.files.items() if r.endswith(".py")]
            source = python[0] if len(python) == 1 else None
        others = [r for r in answer.files if r != rel and not r.endswith(".py")]
        if others:
            out.rejected.append(f"Only {rel} is yours to write; leave out {', '.join(others)}")
        if source is None:
            out.rejected.append(f"The answer has no ```python file={rel} block")
            return out
        out.rejected += module_problems(source, rel, pipe)
        if intent.is_stream:
            out.rejected += stream_problems(source, rel, intent)
        if out.rejected:
            return out
        module = with_registration(intent, with_header(intent, source))
        files = render(root, intent, module_source=module)
        out.files = files
        out.base = {r: text_sha(read_text(root / r)) for r in files}
        result = run_verify(
            root,
            intent.name,
            files=files,
            env=env,
            sample_rows=sample_rows,
            start_date=start_date,
            end_date=end_date,
        )
        last["result"] = result
        out.rejected += feedback(result)
        return out

    return assemble


def _evidence(result: Optional[VerifyResult]) -> str:
    if result is None:
        return ""
    parts = [f"examples {result.examples_passed}/{len(result.examples)}"]
    if result.sample_status == "checked":
        ok = sum(1 for r in result.rules if r.passed)
        parts.append(
            f"rules {ok}/{len(result.rules)} on {sum(result.sample_rows_in.values()):,} sample rows"
        )
    else:
        parts.append(f"rules not checked on real data ({result.sample_reason or 'no sample'})")
    return "Proved without a model: " + ", ".join(parts)


def _loaded(root: Path, name: str) -> Tuple[Intent, str]:
    intent, problems, text = load_intent(root, name)
    if intent is None or text is None:
        raise AIConfigError("The intent is not valid:\n  - " + "\n  - ".join(problems))
    problems = project_problems(root, intent)
    if problems:
        raise AIConfigError("The intent does not fit the project:\n  - " + "\n  - ".join(problems))
    return intent, text


def intent_scope(root: Path, intent: Intent) -> Scope:
    return Scope(
        access=LISTED,
        editable=frozenset(owned_files(root, intent)),
        draft_kind="intent",
        pipeline=intent.pipeline,
        target=intent.name,
    )


def intent_scope_for(root: Path, name: str) -> Scope:
    """What a draft of intent *name* may write, worked out from the intent as it is now."""
    intent, _ = _loaded(Path(root), name)
    return intent_scope(Path(root), intent)


def compile_intent(
    root: Path,
    name: str,
    provider: LLMProvider,
    *,
    note: str = "",
    env: str = "dev",
    sample_rows: int = DEFAULT_SAMPLE_ROWS,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    max_attempts: Optional[int] = None,
    on_attempt: Optional[Callable[[Attempt], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Draft:
    """A draft of the code for intent *name*, proved against it attempt by attempt.

    *start_date*/*end_date*: the window the real sample is read and computed with
    (``requires_dates`` intents; default: the one the examples span).
    """
    from ducta.ai.context import refuse_credentials

    root = Path(root).resolve()
    intent, text = _loaded(root, name)
    intent_rel = intent_path(root, name).relative_to(root).as_posix()
    refuse_credentials(intent_rel, text, provider)
    rel = module_rel_of(root, intent)
    last: Dict[str, Optional[VerifyResult]] = {"result": None}
    draft = run_loop(
        root,
        provider,
        system=prompt_for(intent),
        first_message=first_message(root, intent, text, rel, note),
        scope=intent_scope(root, intent),
        request=f"compile intent {name}",
        assembler=intent_assembler(
            root,
            intent,
            rel,
            env=env,
            sample_rows=sample_rows,
            last=last,
            start_date=start_date,
            end_date=end_date,
        ),
        max_attempts=max_attempts,
        on_attempt=on_attempt,
        seen={intent_rel: text_sha(text)},
        should_stop=should_stop,
        again=AGAIN_INTENT,
    )
    return _finish(draft, last.get("result"), env)


def module_rel_of(root: Path, intent: Intent) -> str:
    from ducta.ai.intent.render import code_folder

    return module_rel(code_folder(root), intent)


def _finish(draft: Draft, result: Optional[VerifyResult], env: str) -> Draft:
    draft.verification = result.to_dict() if result is not None else None
    draft.evidence = _evidence(result)
    draft.env = env
    draft.ok = bool(draft.ok and result is not None and result.ok)
    return draft


def intent_setup(
    root: Path, draft: Draft
) -> Tuple[Scope, str, Callable[[ParsedAnswer], Assembled], str]:
    """What :func:`ducta.ai.revise.revise` needs to continue an intent's conversation."""
    name = draft.target or ""
    intent, _text = _loaded(Path(root), name)
    last: Dict[str, Optional[VerifyResult]] = {"result": None}
    # The revision proves on the same sample the draft was proved on.
    proved = draft.verification or {}
    window = proved.get("sample_window") or {}
    assembler = intent_assembler(
        Path(root),
        intent,
        module_rel_of(Path(root), intent),
        env=draft.env or "dev",
        sample_rows=DEFAULT_SAMPLE_ROWS,
        last=last,
        start_date=window.get("start_date"),
        end_date=window.get("end_date"),
    )
    setattr(assembler, "last", last)
    return intent_scope(Path(root), intent), prompt_for(intent), assembler, AGAIN_INTENT


def finish_revision(draft: Draft, assembler: Any) -> Draft:
    """Attach the proof of a revised intent draft's last attempt."""
    last = getattr(assembler, "last", None) or {}
    return _finish(draft, last.get("result"), draft.env or "dev")


# ── applying ────────────────────────────────────────────────────────────────


def check_before_apply(root: Path, draft: Draft) -> None:
    """Refuse an intent draft whose intent changed after it was compiled."""
    name = draft.target or ""
    rel = intent_path(root, name).relative_to(root).as_posix()
    recorded = (draft.seen or {}).get(rel)
    if recorded is None or text_sha(read_text(root / rel)) != recorded:
        raise AIConflictError(
            f"intents/{name}.intent.yaml changed after draft {draft.id} was compiled: "
            f"compile it again (`ducta compile {name}`)"
        )


def write_lock_for(root: Path, draft: Draft) -> Path:
    """The lock of an applied intent draft: what compiled it and what was proved."""
    from ducta.ai.intent.lock import build_lock, read_lock, write_lock

    root = Path(root)
    name = draft.target or ""
    intent, text = _loaded(root, name)
    result = VerifyResult.from_dict(draft.verification or {"intent": name})
    lock = build_lock(
        root,
        name,
        intent_text=text,
        files=owned_files(root, intent),
        datasets=list(intent.inputs.values()),
        verified=result.summary(),
        edited_by="model",
        compiler={
            "provider": draft.provider,
            "model": draft.model,
            "prompt_version": draft.prompt_version,
            "attempts": len(draft.attempts),
            "draft": draft.id,
        },
        observed_schemas=result.observed_schemas,
        previous=read_lock(root, name),
    )
    return write_lock(root, lock)
