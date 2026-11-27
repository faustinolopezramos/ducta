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

``ducta intent new|status`` and ``ducta compile [--verify]`` (ADR-0002).
"""

from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict, Optional

from loguru import logger  # type: ignore

from ducta.ai.intent.verify import RESULT_MARK, VerifyResult
from ducta.console.core import ExitCode

_STATE_STYLE = {
    "in_sync": ("green", "in sync"),
    "intent_changed": ("yellow", "intent changed"),
    "code_edited": ("yellow", "code edited"),
    "source_changed": ("red", "source changed"),
    "not_compiled": ("dim", "not compiled"),
    "invalid": ("red", "invalid lock"),
}


def _console():
    from rich.console import Console

    return Console(highlight=False)


def _root(parsed_args) -> Optional[Path]:
    from ducta.setting.project.context import find_nearest_project

    start = Path(getattr(parsed_args, "base_path", None) or Path.cwd())
    root = find_nearest_project(start)
    if root is None:
        logger.error(
            "No Ducta project (ducta.yaml) at or above {}: run this inside a project, "
            "or pass --base-path",
            start,
        )
    return root


def handle_intent(parsed_args) -> int:
    command = getattr(parsed_args, "intent_command", "")
    if command == "new":
        return _new(parsed_args)
    if command == "status":
        return _status(parsed_args)
    logger.error("Unknown intent command: {}", command)
    return ExitCode.GENERAL_ERROR.value


def _new(parsed_args) -> int:
    from ducta.ai.intent.spec import NEW_TEMPLATE, intent_path, valid_name

    root = _root(parsed_args)
    if root is None:
        return ExitCode.CONFIGURATION_ERROR.value
    name = parsed_args.name
    if not valid_name(name):
        logger.error(
            "'{}' cannot name an intent: use letters, digits and _ (it names the pipeline, "
            "the node and the function)",
            name,
        )
        return ExitCode.VALIDATION_ERROR.value
    path = intent_path(root, name)
    if path.exists():
        logger.error("{} already exists; edit it, or pick another name", path.relative_to(root))
        return ExitCode.VALIDATION_ERROR.value
    if (root / "pipelines" / f"{name}.yaml").exists():
        logger.error(
            "Pipeline '{}' already exists: an intent compiles into a pipeline of its own name",
            name,
        )
        return ExitCode.VALIDATION_ERROR.value
    sources = getattr(parsed_args, "sources", None) or ["source_dataset"]
    text = NEW_TEMPLATE.format(
        name=name,
        source=", ".join(sources),
        produces=getattr(parsed_args, "produces", None) or f"gold.{name}",
    )
    if len(sources) > 1:
        # The template's `given` holds one input; list them all.
        text = text.replace(
            f"      {', '.join(sources)}: []",
            "\n".join(f"      {s}: []" for s in sources),
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    console = _console()
    console.print(f"[green]✓[/] Wrote {path.relative_to(root)}")
    for missing in _not_in_catalog(root, sources, getattr(parsed_args, "produces", None)):
        # Said now, not at compile time: the intent is written either way.
        console.print(
            f"  [yellow]![/] '{missing}' is not in the catalog yet: declare it there "
            "before compiling (its format and location are the catalog's)"
        )
    console.print(
        "  Fill in want, columns and examples, then: "
        f"[bold]ducta compile {name}[/] (a model writes the code) or write "
        f"the function yourself and run [bold]ducta compile --verify {name}[/]."
    )
    return ExitCode.SUCCESS.value


def _not_in_catalog(root: Path, sources: list, produces: Optional[str]) -> list:
    """The datasets ``intent new`` was given that the catalog does not have."""
    if sources == ["source_dataset"] and not produces:
        return []  # the template's placeholders: nothing was given
    try:
        from ducta.setting.project.reader import read_project

        catalog = read_project(root, expand=False).catalog or {}
    except Exception:  # noqa: BLE001 — a hint only; compile says it in full
        return []
    named = [s for s in sources if s != "source_dataset"] + ([produces] if produces else [])
    return [ds for ds in named if ds not in catalog]


def _status(parsed_args) -> int:
    from ducta.ai.intent.lock import intent_state
    from ducta.ai.intent.spec import intent_type_of, list_intents

    root = _root(parsed_args)
    if root is None:
        return ExitCode.CONFIGURATION_ERROR.value
    names = list_intents(root)
    observed: Dict[str, Dict[str, str]] = {}
    if getattr(parsed_args, "deep", False) and names:
        observed = _observed_schemas(root, names, getattr(parsed_args, "env", "dev"))
    states = [intent_state(root, n, observed_schemas=observed or None) for n in names]
    if getattr(parsed_args, "output_format", "rich") == "json":
        print(json.dumps([s.to_dict() for s in states], indent=2))
        return ExitCode.SUCCESS.value
    console = _console()
    if not states:
        console.print("No intents yet. Create one with [bold]ducta intent new <name>[/].")
        return ExitCode.SUCCESS.value
    from rich.table import Table

    table = Table(box=None, pad_edge=False, header_style="bold dim")
    for col in ("INTENT", "TYPE", "STATE", "SINCE LOCK", "DO"):
        table.add_column(col)
    for s in states:
        style, label = _STATE_STYLE.get(s.state, ("", s.state))
        table.add_row(
            s.name,
            intent_type_of(root, s.name),
            f"[{style}]● {label}[/]",
            "; ".join(s.details) if not s.in_sync else "—",
            s.next_step or "—",
        )
    console.print(table)
    return ExitCode.SUCCESS.value


def _observed_schemas(root: Path, names: list, env: str) -> Dict[str, Dict[str, str]]:
    """The real schema of every input of the compiled intents (``--deep``; starts Spark)."""
    from ducta.ai.intent.lock import read_lock
    from ducta.gate.input import InputLoader
    from ducta.setting.project.context import load_project_context

    try:
        _, ctx = load_project_context(root, env, chdir=True)
    except Exception as e:  # noqa: BLE001
        logger.warning("--deep: the project does not load in {} ({}); schemas not read", env, e)
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for name in names:
        lock = read_lock(root, name)
        node = (getattr(ctx, "nodes_config", {}) or {}).get(name)
        if lock is None or not node:
            continue
        if not node.get("input"):
            # A stream node reads through its stream: read its inputs as tables.
            node = {"input": {f"input_{i}": ds for i, ds in enumerate(lock.inputs)}}
        setattr(ctx, "sample_rows", 1)
        try:
            frames = InputLoader(ctx).load_inputs(node, name)
        except Exception as e:  # noqa: BLE001 — unreadable input: nothing to compare
            logger.warning("--deep: the inputs of {} cannot be read here ({})", name, e)
            continue
        finally:
            setattr(ctx, "sample_rows", None)
        raw = node.get("input")
        datasets = list(raw.values()) if isinstance(raw, dict) else list(raw or [])
        for ds, frame in zip(datasets, frames, strict=False):
            out[ds] = {f.name: f.dataType.simpleString() for f in frame.schema.fields}
    return out


# ── compile ─────────────────────────────────────────────────────────────────


def handle_compile(parsed_args) -> int:
    if getattr(parsed_args, "verify", False) and getattr(parsed_args, "stub", False):
        logger.error("--verify and --stub do different things: pass one")
        return ExitCode.VALIDATION_ERROR.value
    if getattr(parsed_args, "verify", False):
        return _verify(parsed_args)
    if getattr(parsed_args, "stub", False):
        return _stub(parsed_args)
    return _compile(parsed_args)


def _stub(parsed_args) -> int:
    """The files an intent compiles into, without a model: the YAML, and a function to fill."""
    from ducta.ai.intent.render import code_folder, is_stub, module_rel, render
    from ducta.ai.intent.spec import load_intent, project_problems

    root = _root(parsed_args)
    if root is None:
        return ExitCode.CONFIGURATION_ERROR.value
    name = parsed_args.name
    intent, problems, _text = load_intent(root, name)
    if intent is None:
        _print_problems(problems, f"intents/{name}.intent.yaml is not valid")
        return ExitCode.CONFIGURATION_ERROR.value
    problems = project_problems(root, intent)
    if problems:
        _print_problems(problems, "The intent does not fit the project")
        return ExitCode.CONFIGURATION_ERROR.value
    rel = module_rel(code_folder(root), intent)
    module = root / rel
    existing = module.read_text(encoding="utf-8") if module.is_file() else None
    console = _console()
    for path, text in render(root, intent, module_source=existing).items():
        target = root / path
        if path == rel and existing is not None:
            console.print(f"  [dim]= {path} (kept: your function)[/]")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        console.print(f"  [green]+[/] {path}")
    todo = existing is None or is_stub(existing)
    console.print(
        (f"\nWrite {intent.node}() in {rel}, then " if todo else "\nNext: ")
        + f"[bold]ducta compile --verify {name}[/]"
    )
    return ExitCode.SUCCESS.value


def _verify(parsed_args) -> int:
    from ducta.ai.intent.spec import load_intent
    from ducta.ai.intent.verify import verify_project

    root = _root(parsed_args)
    if root is None:
        return ExitCode.CONFIGURATION_ERROR.value
    name = parsed_args.name
    as_json = getattr(parsed_args, "output_format", "rich") == "json"
    intent, problems, text = load_intent(root, name)
    if intent is None:
        if as_json:
            result = VerifyResult(intent=name, static_errors=problems).decide()
            print(RESULT_MARK + json.dumps(result.to_dict()))
        else:
            _print_problems(problems, f"intents/{name}.intent.yaml is not valid")
        return ExitCode.CONFIGURATION_ERROR.value
    console = _console()
    if not as_json:
        console.print(f"[bold]Verifying[/] {name} against its intent  [dim]· no model[/]")
    if not getattr(parsed_args, "no_lock", False):
        from ducta.ai.intent.render import refresh_pipeline

        rewritten = refresh_pipeline(root, intent)
        if rewritten and not as_json:
            console.print(f"  [green]~[/] {rewritten} written again from the intent")
    result = verify_project(
        root,
        name,
        env=parsed_args.env,
        sample_rows=max(1, int(parsed_args.sample_rows)),
        start_date=getattr(parsed_args, "start_date", None),
        end_date=getattr(parsed_args, "end_date", None),
    )
    if as_json:
        print(RESULT_MARK + json.dumps(result.to_dict(), default=str))
    else:
        print_result(console, result)
    if not result.ok:
        if not as_json:
            console.print("\n[red]✗[/] Not proved: the lock was left as it is.")
        return ExitCode.VALIDATION_ERROR.value
    if getattr(parsed_args, "no_lock", False):
        return ExitCode.SUCCESS.value
    message = _lock_after_verify(root, intent, text or "", result)
    if not as_json:
        console.print(f"\n[green]✓[/] {message}")
    return ExitCode.SUCCESS.value


def _lock_after_verify(root: Path, intent: Any, text: str, result: VerifyResult) -> str:
    from ducta.ai.intent.lock import relock_after_verify

    lock, previous, changed = relock_after_verify(
        root,
        intent,
        text,
        verified=result.summary(),
        observed_schemas=result.observed_schemas,
    )
    if previous is None:
        return f"Lock written · edited_by: {lock.edited_by}"
    if changed:
        return (
            f"Lock updated · edited_by: {lock.edited_by} · {len(changed)} file(s) changed "
            "since the last proof"
        )
    return f"Lock updated · edited_by: {lock.edited_by}"


def _print_problems(problems: list, title: str) -> None:
    console = _console()
    console.print(f"[red]✗[/] {title}:")
    for p in problems:
        console.print(f"  - {p}")


def _secs(result: VerifyResult, step: str) -> str:
    value = result.seconds.get(step)
    return f"[dim]{value:.1f}s[/]" if value is not None else ""


def print_result(console: Any, result: VerifyResult) -> None:
    """The proof, step by step, as the CLI shows it (``compile`` and ``--verify``)."""
    ok, bad = "[green]✓[/]", "[red]✗[/]"
    if result.static_errors:
        console.print(f"    {bad} static   check + preflight")
        for e in result.static_errors[:8]:
            console.print(f"               {e}")
        return
    console.print(f"    {ok} static   check + preflight  {_secs(result, 'static')}")
    total = len(result.examples)
    mark = ok if result.examples_passed == total and total else bad
    console.print(
        f"    {mark} examples {result.examples_passed}/{total}  {_secs(result, 'examples')}"
    )
    for ex in result.examples:
        if ex.ok:
            continue
        console.print(f'               "{ex.name}": {ex.problem}')
        for row in ex.missing:
            console.print(f"               expected  {_row(row)}")
        for row in ex.unexpected:
            console.print(f"               got       {_row(row)}")
    for p in result.type_problems:
        console.print(f"    {bad} types    {p}")
    if result.sample_status == "checked":
        names = " · ".join(r.check for r in result.rules) or "none"
        mark = bad if result.rule_errors else ok
        rows_in = sum(result.sample_rows_in.values())
        console.print(f"    {mark} rules    {names}  {_secs(result, 'rules')}")
        console.print(
            f"               on a sample: {rows_in:,} input rows → {result.sample_rows_out:,} rows"
        )
        for r in result.rules:
            if not r.passed:
                color = "red" if r.severity == "error" else "yellow"
                console.print(f"               [{color}]{r.check}[/]: {r.message}")
    elif result.sample_status == "failed":
        console.print(f"    {bad} rules    {result.sample_reason}")
    else:
        console.print(f"    [yellow]![/] rules    not checked on real data: {result.sample_reason}")
    if result.runtime_only:
        console.print(
            f"    [dim]· {', '.join(result.runtime_only)}: checked when the pipeline runs[/]"
        )
    covered = len(result.columns_covered)
    total_cols = covered + len(result.columns_uncovered)
    console.print(f"\n  [bold]Coverage[/]  columns {covered}/{total_cols} have an expected value")
    if result.columns_uncovered:
        console.print(
            f"            [yellow]![/] no example checks {', '.join(result.columns_uncovered)}"
        )


def _row(row: Dict[str, Any]) -> str:
    return " · ".join(f"{k} {v}" for k, v in row.items())


def _compile(parsed_args) -> int:
    from ducta.ai.config import load_config
    from ducta.ai.drafts import save_draft
    from ducta.ai.errors import AIError
    from ducta.ai.intent.compile import compile_intent
    from ducta.ai.providers import make_provider

    root = _root(parsed_args)
    if root is None:
        return ExitCode.CONFIGURATION_ERROR.value
    name = parsed_args.name
    as_json = getattr(parsed_args, "output_format", "rich") == "json"
    console = _console()
    try:
        config = load_config()
        config.require_model()
        provider = make_provider(config)
        if not as_json:
            where = "locally" if config.is_local else f"at {config.endpoint} (the intent is sent)"
            console.print(
                f"[bold]Compiling[/] intents/{name}.intent.yaml  "
                f"[dim]· {config.provider}/{config.model} {where}[/]"
            )

        def report(attempt: Any) -> None:
            if as_json:
                return
            status = (
                "[green]proved[/]"
                if not attempt.errors and not attempt.rejected
                else f"[yellow]{attempt.errors + len(attempt.rejected)} problem(s)[/]"
            )
            console.print(f"\n  attempt {attempt.number}  {status}")
            for message in attempt.messages[:4]:
                console.print(f"    [dim]{message[:300]}[/]")

        with console.status("Waiting for the model…") if not as_json else nullcontext():
            draft = compile_intent(
                root,
                name,
                provider,
                note=getattr(parsed_args, "note", "") or "",
                env=parsed_args.env,
                sample_rows=max(1, int(parsed_args.sample_rows)),
                start_date=getattr(parsed_args, "start_date", None),
                end_date=getattr(parsed_args, "end_date", None),
                max_attempts=getattr(parsed_args, "attempts", None),
                on_attempt=report,
            )
    except AIError as e:
        logger.error(e.message)
        return int(e.exit_code)
    save_draft(root, draft)
    if as_json:
        print(json.dumps({**draft.to_dict(), "diff": draft.diff(root)}, indent=2, default=str))
        return ExitCode.SUCCESS.value if draft.ok else ExitCode.VALIDATION_ERROR.value
    if draft.verification:
        console.print("")
        print_result(console, VerifyResult.from_dict(draft.verification))
    console.print(f"\n  [bold]Draft {draft.id}[/] · {len(draft.files)} file(s)")
    for rel in draft.files:
        verb = "~" if draft.base.get(rel) else "+"
        console.print(f"    [green]{verb}[/] {rel}")
    if not draft.ok:
        console.print(
            "\n[red]✗[/] Not proved. Ask for a change with "
            f'[bold]ducta ai revise {draft.id} --note "…"[/], try more [bold]--attempts[/], '
            "or apply it with [bold]ducta ai apply "
            f"{draft.id} --force[/], fix it by hand and run [bold]ducta compile --verify {name}[/]."
        )
        return ExitCode.VALIDATION_ERROR.value
    return _review(console, root, draft, parsed_args)


def _review(console: Any, root: Path, draft: Any, parsed_args) -> int:
    """``[d]iff [a]pply [r]evise [q]uit`` — or apply straight away with --yes."""
    from ducta.ai.apply import apply_draft

    if parsed_args.yes:
        return _apply(console, root, draft, apply_draft)
    if not sys.stdin.isatty():
        console.print(
            f"\nNothing written: not a terminal. Apply it with [bold]ducta ai apply {draft.id} "
            "--yes[/], or pass --yes."
        )
        return ExitCode.VALIDATION_ERROR.value
    while True:
        choice = input("\n  [d]iff  [a]pply  [r]evise with a note  [q]uit  › ").strip().lower()
        if choice in ("d", "diff"):
            from rich.syntax import Syntax

            console.print(Syntax(draft.diff(root) or "(no changes)", "diff", word_wrap=True))
        elif choice in ("a", "apply"):
            return _apply(console, root, draft, apply_draft)
        elif choice in ("r", "revise"):
            note = input("  What should change? ").strip()
            if note:
                return _revise(console, root, draft, note, parsed_args)
        elif choice in ("q", "quit", ""):
            console.print(
                f"Nothing written. Draft {draft.id} is kept: [bold]ducta ai apply {draft.id}[/]."
            )
            return ExitCode.SUCCESS.value


def _apply(console: Any, root: Path, draft: Any, apply_draft: Any) -> int:
    from ducta.ai.errors import AIError

    try:
        apply_draft(root, draft)
    except AIError as e:
        logger.error(e.message)
        return int(e.exit_code)
    name = draft.target
    console.print(f"\n[green]✓[/] Applied. Lock written: intents/{name}.lock.json")
    console.print(f"  run it:  [bold]ducta start -e {draft.env or 'dev'} -p {name}[/]")
    return ExitCode.SUCCESS.value


def _revise(console: Any, root: Path, draft: Any, note: str, parsed_args) -> int:
    from ducta.ai.config import load_config
    from ducta.ai.drafts import save_draft
    from ducta.ai.errors import AIError
    from ducta.ai.providers import make_provider
    from ducta.ai.revise import revise

    try:
        provider = make_provider(load_config())
        with console.status("Waiting for the model…"):
            revised = revise(root, draft, note, provider)
    except AIError as e:
        logger.error(e.message)
        return int(e.exit_code)
    save_draft(root, revised)
    if revised.verification:
        print_result(console, VerifyResult.from_dict(revised.verification))
    if not revised.ok:
        console.print(f"\n[red]✗[/] Revision {revised.id} is not proved.")
        return ExitCode.VALIDATION_ERROR.value
    console.print(f"\n  [bold]Draft {revised.id}[/] (revises {draft.id})")
    return _review(console, root, revised, parsed_args)
