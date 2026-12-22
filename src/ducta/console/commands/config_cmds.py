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
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

from ducta import state
from ducta.console import execution
from ducta.console.config import ConfigManager
from ducta.console.core import CLIConfig, ConfigurationError, ExitCode, ValidationError


def handle_config(parsed_args, config: Optional[CLIConfig] = None) -> int:
    cmd = getattr(parsed_args, "config_command", None)

    # `--out` is where the user stands, not the project root this command is
    # about to move to: `config convert --out conv` from a subfolder used to
    # write into <project>/conv.
    if getattr(parsed_args, "out", None):
        parsed_args.out = str(Path(parsed_args.out).expanduser().resolve())

    # The schema is static: it needs no loadable project.
    if cmd == "schema":
        return _handle_schema(parsed_args)

    if cmd == "validate" and getattr(parsed_args, "output_format", "rich") == "json":
        # A project that cannot even be found is still an answer in JSON.
        try:
            config_manager = _init_config_manager(parsed_args, config)
        except Exception as e:  # noqa: BLE001 — reported, with its exit code
            return _print_validation_json(parsed_args, {}, e)
        return _handle_validate(parsed_args, config_manager)

    config_manager = _init_config_manager(parsed_args, config)

    if cmd == "list-pipelines":
        return _handle_list_pipelines(parsed_args, config_manager)
    elif cmd == "pipeline-info":
        return _handle_pipeline_info(parsed_args, config_manager)
    elif cmd == "validate":
        return _handle_validate(parsed_args, config_manager)
    elif cmd in _INSPECT_COMMANDS:
        return _handle_inspect(cmd, parsed_args, config_manager)
    else:
        logger.error("Unknown config command: {}", cmd)
        return ExitCode.GENERAL_ERROR.value


def _init_config_manager(parsed_args, config: Optional[CLIConfig] = None) -> ConfigManager:
    config_manager = ConfigManager(
        base_path=getattr(parsed_args, "base_path", config.base_path if config else None)
    )
    config_manager.change_to_config_directory()
    return config_manager


def _handle_list_pipelines(parsed_args, config_manager: ConfigManager) -> int:
    try:
        env = getattr(parsed_args, "env", None) or "base"
        filter_pattern = getattr(parsed_args, "filter_pattern", None)
        output_format = getattr(parsed_args, "output_format", "table")

        context_init = execution.ContextInitializer(config_manager)
        context = context_init.initialize(env, quiet=True)
        from ducta.core import PipelineExecutor

        exec_obj = PipelineExecutor(context)
        pipeline_names = exec_obj.list_pipelines()
        if filter_pattern:
            pipeline_names = [p for p in pipeline_names if filter_pattern.lower() in p.lower()]

        if not pipeline_names:
            msg = "No pipelines found"
            if filter_pattern:
                msg += f" matching '{filter_pattern}'"
            logger.warning(msg)
            return ExitCode.SUCCESS.value

        pipeline_infos = []
        for name in sorted(pipeline_names):
            info = exec_obj.get_pipeline_info(name)
            spec = context.pipelines.get(name, {}) if isinstance(context.pipelines, dict) else {}
            pipeline_infos.append(
                {
                    "name": name,
                    "type": spec.get("type", "batch") if isinstance(spec, dict) else "batch",
                    "nodes": info.get("nodes", []),
                    "description": info.get("description", ""),
                }
            )

        if output_format == "json":
            print(json.dumps(pipeline_infos, indent=2))
            return ExitCode.SUCCESS.value

        if output_format == "list":
            for p in pipeline_infos:
                logger.info("  - {}", p["name"])
            return ExitCode.SUCCESS.value

        from ducta.console.ux.formatters import create_table, get_console

        console = get_console()
        table = create_table(title=f"Pipelines (env: {env})", show_lines=False)
        if console and table:
            table.add_column("Name", style="cyan bold", no_wrap=True)
            table.add_column("Type", style="green")
            table.add_column("Nodes", style="dim", justify="right")
            table.add_column("Description", style="dim")
            for p in pipeline_infos:
                table.add_row(p["name"], p["type"], str(len(p["nodes"])), p["description"] or "")
            console.print(table)
        else:
            for p in pipeline_infos:
                logger.info("  - {} ({}, {} nodes)", p["name"], p["type"], len(p["nodes"]))

        return ExitCode.SUCCESS.value
    except ValidationError as e:
        # A mistyped --env is an argument error (3), as with `start` and `check`.
        logger.error("{}", e)
        for label, text in e.hints:
            logger.info("  {}: {}", label, text)
        return e.exit_code
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Failed to list pipelines: {}", e)
        return ExitCode.EXECUTION_ERROR.value


def _log_preflight_report(name: str, report, prefix: str = "") -> None:
    """One pipeline's verdict, then each problem on its own indented line.

    *prefix* carries the layered variant's ``"(layer) "`` tag.
    """
    counts = []
    if report.errors:
        counts.append(f"{len(report.errors)} error(s)")
    if report.warnings:
        counts.append(f"{len(report.warnings)} warning(s)")
    marker = "✗" if report.errors else ("!" if report.warnings else "✓")
    detail = f" — {', '.join(counts)}" if counts else ""
    # At their own level: an error read as INFO, the same colour as "✓ etl".
    log = logger.error if report.errors else (logger.warning if report.warnings else logger.info)
    log("{} {}{}{}", marker, prefix, name, detail)
    for err in report.errors:
        logger.error("    {}", err)
    for warn in report.warnings:
        logger.warning("    {}", warn)


def _environment_warnings(context: Any = None) -> List[str]:
    """Version combinations known to fail and, for a local project, the Spark defaults
    it leaves unset that change results. ``context`` is None when the project did not load.
    """
    from ducta.runtime_check import _version, config_warnings, stack_warnings

    found = list(stack_warnings())
    if context is not None and str(getattr(context, "execution_mode", "")).lower() == "local":
        global_config = getattr(context, "global_config", None) or {}
        if _uses_spark(context, global_config) and not _version("pyspark"):
            # `check` reads no data, so it passed; `start` then failed on the first read.
            found.append(
                "PySpark is not installed, and this project runs on Spark: `ducta start` "
                "will fail. Install it: pip install 'ducta[spark]'."
            )
        found.extend(config_warnings(global_config.get("spark_config") or {}))
    return found


def _uses_spark(context: Any, global_config: Dict[str, Any]) -> bool:
    """Whether any dataset runs on Spark (the default engine), or any node is a stream."""
    default = str(global_config.get("engine") or "spark")
    for config in (
        getattr(context, "input_config", None) or {},
        getattr(context, "output_config", None) or {},
    ):
        for entry in config.values():
            if isinstance(entry, dict) and str(entry.get("engine") or default) == "spark":
                return True
    from ducta.setting.dependency_inference import is_streaming_node

    nodes = getattr(context, "nodes_config", None) or {}
    return any(is_streaming_node(cfg or {}) for cfg in nodes.values()) or (
        default == "spark" and not (getattr(context, "input_config", None) or {})
    )


def _governance_problems() -> list:
    """The project's governance warnings (missing owners and contracts, ``metadata.pii``
    that protects nothing): advice, never a reason to fail. Empty when the project in the
    working directory does not load as a v2 project."""
    try:
        from ducta.setting.governance import governance_problems
        from ducta.setting.project.loader import validate_project

        return governance_problems(validate_project(Path.cwd()))
    except Exception:  # noqa: BLE001 — config problems are reported on their own
        return []


def _wiring_problems() -> list:
    """Connections and checks that load but probably do not do what was meant (a dataset
    read that nothing writes, a check naming a column the dataset does not declare, an
    `after` the data already implies...): warnings and notes, never a reason to fail. Empty when the project in the working directory
    does not load as a v2 project."""
    try:
        from ducta.setting.project.loader import validate_project
        from ducta.setting.project.quality_advice import quality_problems
        from ducta.setting.project.wiring import dependency_notes, wiring_problems

        project = validate_project(Path.cwd())
        return wiring_problems(project) + quality_problems(project) + dependency_notes(project)
    except Exception:  # noqa: BLE001 — config problems are reported on their own
        return []


#: One line per kind of advice: what a new project lacks is no reason for a wall of text.
_GOVERNANCE_KINDS = {
    "governance.missing_owner": "{n} pipeline(s) or dataset(s) without an owner (metadata.owner): {names}",
    "governance.missing_contract": "{n} dataset(s) other pipelines read with no quality "
    "contract: {names}",
    "governance.pii_downstream": "{n} dataset(s) built from personal data that list no "
    "metadata.pii (`pii: []` if none): {names}",
}


def _governance_summary(problems: list) -> List[tuple]:
    """``(level, line)`` to print: each warning on its own (a ``metadata.pii`` column that
    masks nothing is a mistake to fix), the advice one line per kind, a few names shown."""
    lines: List[tuple] = []
    grouped: Dict[str, List[str]] = {}
    for problem in problems:
        if problem.severity == "warning" or problem.code not in _GOVERNANCE_KINDS:
            lines.append((problem.severity, problem.message))
        else:
            grouped.setdefault(problem.code, []).append(
                str(problem.dataset or problem.pipeline or "?")
            )
    for code, names in grouped.items():
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        lines.append(("info", _GOVERNANCE_KINDS[code].format(n=len(names), names=shown)))
    if grouped:
        lines.append(("info", "details: ducta check --output-format json"))
    return lines


def _validation_document(
    env: str, reports: dict, error: Optional[BaseException], context: Any = None
) -> dict:
    """``config validate --output-format json``: every problem, located and with its fix."""
    from ducta.setting.problems import parse_problems

    pipelines = {}
    for name in sorted(reports):
        report = reports[name]
        problems = parse_problems(report.errors, report.warnings, source="preflight")
        pipelines[name] = {"ok": report.ok, "problems": [p.to_dict() for p in problems]}
    config_error = []
    if error is not None:
        # A ProjectConfigError (one located string per problem) usually arrives
        # wrapped in a ConfigurationError: walk the cause chain to find it.
        found: Optional[BaseException] = error
        seen: set = set()
        while found is not None and not getattr(found, "problems", None) and id(found) not in seen:
            seen.add(id(found))
            found = found.__cause__ or found.__context__
        raw = getattr(found, "problems", None) or [str(error)]
        config_error = [p.to_dict() for p in parse_problems(raw, source="config")]
    return {
        "ok": error is None and all(p["ok"] for p in pipelines.values()),
        "env": env,
        "pipelines": pipelines,
        "config_error": config_error,
        # Python/Spark/Java/pandas combinations known to fail, and Spark defaults
        # left unset that change results: warnings, not errors.
        "environment": _environment_warnings(context),
        # Owners, contracts and personal data the project leaves undeclared: advice.
        "governance": [p.to_dict() for p in _governance_problems()] if error is None else [],
        # Connections that load but read nothing, or a type its nodes do not need; and
        # `after`/`depends_on` the data already implies, or does not back (source graph).
        "wiring": [p.to_dict() for p in _wiring_problems()] if error is None else [],
    }


def _print_validation_json(
    parsed_args, reports: dict, error: Optional[BaseException] = None, context: Any = None
) -> int:
    env = getattr(parsed_args, "env", None) or "base"
    document = _validation_document(env, reports, error, context)
    print(json.dumps(document, indent=2, ensure_ascii=False, default=str))
    if error is None:
        return ExitCode.SUCCESS.value if document["ok"] else ExitCode.VALIDATION_ERROR.value
    if isinstance(error, ConfigurationError):
        return ExitCode.CONFIGURATION_ERROR.value
    if isinstance(error, ValidationError):
        return ExitCode.VALIDATION_ERROR.value
    return ExitCode.EXECUTION_ERROR.value


def _handle_validate(parsed_args, config_manager: ConfigManager) -> int:
    """Preflight-validate one pipeline (or all) and report configuration errors."""
    as_json = getattr(parsed_args, "output_format", "rich") == "json"
    try:
        env = getattr(parsed_args, "env", None) or "base"
        target = getattr(parsed_args, "pipeline", None)

        context_init = execution.ContextInitializer(config_manager)
        context = context_init.initialize(env)

        from ducta.core.preflight import validate_all_pipelines, validate_pipeline

        if target:
            reports = {target: validate_pipeline(context, target)}
        else:
            reports = validate_all_pipelines(context)
            if not reports and not as_json:
                logger.warning("No pipelines found to validate")
                return ExitCode.SUCCESS.value

        if as_json:
            return _print_validation_json(parsed_args, reports, context=context)

        for warning in _environment_warnings(context):
            logger.warning("Environment: {}", warning)
        for level, line in _governance_summary(_governance_problems()):
            (logger.warning if level == "warning" else logger.info)("Governance: {}", line)
        for problem in _wiring_problems():
            where = f"{problem.file}:{problem.line}" if problem.line else problem.file
            label = {"quality": "Quality", "graph": "Dependencies"}.get(problem.source, "Wiring")
            log = logger.info if problem.severity == "info" else logger.warning
            log("{}: {} {}", label, where or "?", problem.message)

        total_errors = 0
        for name in sorted(reports):
            report = reports[name]
            total_errors += len(report.errors)
            _log_preflight_report(name, report)

        if total_errors:
            logger.error("{} error(s): fix them before running", total_errors)
            return ExitCode.VALIDATION_ERROR.value
        logger.success("The project is valid in {} ({} pipeline(s) checked)", env, len(reports))
        return ExitCode.SUCCESS.value
    except ValidationError as e:
        # A mistyped --env: the same code `ducta start` exits with.
        if as_json:
            return _print_validation_json(parsed_args, {}, e)
        logger.error("{}", e)
        for label, text in e.hints:
            logger.info("  {}: {}", label, text)
        return e.exit_code
    except ConfigurationError as e:
        if as_json:
            return _print_validation_json(parsed_args, {}, e)
        # The project does not load: the same code `ducta start` exits with.
        logger.error("{}", e)
        return ExitCode.CONFIGURATION_ERROR.value
    except Exception as e:  # noqa: BLE001 — the CLI reports it instead of a traceback
        if as_json:
            return _print_validation_json(parsed_args, {}, e)
        logger.error("Failed to validate configuration: {}", e)
        return ExitCode.EXECUTION_ERROR.value


def _handle_pipeline_info(parsed_args, config_manager: ConfigManager) -> int:
    try:
        env = getattr(parsed_args, "env", None) or "base"
        logger.debug("Fetching pipeline info for environment: '{}'", env)
        context_init = execution.ContextInitializer(config_manager)
        context = context_init.initialize(env)
        from ducta.core import PipelineExecutor

        exec_obj = PipelineExecutor(context)
        info = exec_obj.get_pipeline_info(parsed_args.pipeline)
        if not info.get("exists"):
            # Exit 0 with "Exists: False" read as success to any script.
            import difflib

            available = sorted(exec_obj.list_pipelines())
            close = difflib.get_close_matches(parsed_args.pipeline, available, n=1)
            hint = f" Did you mean '{close[0]}'?" if close else ""
            logger.error("Pipeline '{}' not found.{}", parsed_args.pipeline, hint)
            logger.info("Available: {}", ", ".join(available) or "none")
            return ExitCode.VALIDATION_ERROR.value

        nodes = info.get("nodes") or []
        logger.info("{} · {} node(s)", parsed_args.pipeline, len(nodes))
        if info.get("description"):
            logger.info("  description  {}", info["description"])
        logger.info("  nodes        {}", ", ".join(nodes) or "none")
        logger.info("  environment  {}", env)
        return ExitCode.SUCCESS.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Failed to get pipeline info: {}", e)
        return ExitCode.EXECUTION_ERROR.value


def _handle_schema(parsed_args) -> int:
    import json

    from ducta.setting.project.decompile import write_schemas
    from ducta.setting.project.schema import json_schema

    out = getattr(parsed_args, "out", None)
    if out:
        write_schemas(Path(out))
        logger.success("JSON Schemas written under {}", Path(out).resolve() / state.SCHEMA_DIR)
    else:
        print(json.dumps(json_schema(), indent=2))
    return ExitCode.SUCCESS.value


_INSPECT_COMMANDS = ("show", "explain", "diff", "graph", "convert")


def _handle_inspect(cmd: str, parsed_args, config_manager: ConfigManager) -> int:
    """``show`` / ``explain`` / ``diff`` / ``graph`` / ``convert``: what the project
    resolves to."""
    from ducta.setting.project.loader import ProjectConfigError

    assert config_manager.project_root is not None  # ConfigManager requires a project
    root = Path(config_manager.project_root)
    try:
        if cmd == "show":
            return _show(root, parsed_args)
        if cmd == "explain":
            return _explain(root, parsed_args)
        if cmd == "diff":
            return _diff(root, parsed_args)
        if cmd == "graph":
            return _graph(root, parsed_args)
        return _convert(root, parsed_args)
    except ProjectConfigError as e:
        for problem in e.problems:
            logger.error("{}", problem)
        return ExitCode.VALIDATION_ERROR.value


def _env(value: Optional[str]) -> Optional[str]:
    return None if value in (None, "base") else value


def _graph(root: Path, parsed_args) -> int:
    """``config graph``: what waits for what, declared or deduced, and the chain."""
    import difflib

    from ducta.setting.project.graph import project_graph
    from ducta.setting.project.loader import validate_project

    project = validate_project(root, _env(getattr(parsed_args, "env", None)))
    target = getattr(parsed_args, "pipeline", None)
    if target and target not in project.pipelines:
        close = difflib.get_close_matches(target, list(project.pipelines), n=1)
        hint = f" — did you mean '{close[0]}'?" if close else ""
        logger.error("No pipeline '{}'{}", target, hint)
        return ExitCode.VALIDATION_ERROR.value
    data = project_graph(project, target)
    if getattr(parsed_args, "output_format", "rich") == "json":
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return ExitCode.SUCCESS.value
    for name, pipeline in data["pipelines"].items():
        print(name)
        for edge in pipeline["depends_on"]:
            verb = "reads live" if edge["live"] and not edge["declared"] else "runs after"
            print(f"  {verb}  {edge['source']}  ({_why(edge)})")
        for node, edges in pipeline["nodes"].items():
            print(f"  · {node}")
            for edge in edges:
                print(f"      after {edge['source']}  ({_why(edge)})")
        if target:
            print(f"\n`ducta start --pipeline {name}` runs: {' → '.join(pipeline['chain'])}")
    return ExitCode.SUCCESS.value


def _why(edge: Dict[str, Any]) -> str:
    """Why an edge exists, in a few words: declared, deduced from datasets, live."""
    datasets = ", ".join(edge["datasets"])
    if edge["live"]:
        said = f"a stream writes {datasets}: not run first"
        return f"declared; {said}" if edge["declared"] else said
    if edge["declared"] and edge["inferred"]:
        return f"declared, and deduced from {datasets}"
    if edge["inferred"]:
        return f"deduced from {datasets}"
    return "declared"


def _show(root: Path, parsed_args) -> int:
    from ducta.setting.project import inspect

    env = _env(getattr(parsed_args, "env", None))
    fmt = getattr(parsed_args, "output_format", "yaml")
    if getattr(parsed_args, "engine", False):
        from ducta.setting.project.loader import compile_project, validate_project

        data: Any = compile_project(validate_project(root, env))
    elif getattr(parsed_args, "ml", False):
        data = inspect.ml_plan(root, env, getattr(parsed_args, "pipeline", None))
    elif getattr(parsed_args, "quality", False):
        data = inspect.quality_plan(root, env, getattr(parsed_args, "pipeline", None))
    else:
        data = inspect.resolved_tree(root, env, getattr(parsed_args, "pipeline", None))
    print(inspect.dump(data, fmt), end="")
    return ExitCode.SUCCESS.value


def _explain(root: Path, parsed_args) -> int:
    import difflib

    from ducta.setting.project import inspect
    from ducta.setting.project.loader import apply_environment, read_project

    env = _env(getattr(parsed_args, "env", None))
    result = inspect.explain(root, parsed_args.path, env)
    dotted = ".".join(result.path)
    if not result.found:
        tree = apply_environment(read_project(root), env)
        parent: Any = tree
        for key in result.path[:-1]:
            parent = parent.get(key, {}) if isinstance(parent, dict) else {}
        siblings = list(parent) if isinstance(parent, dict) else []
        close = difflib.get_close_matches(result.path[-1], [str(k) for k in siblings], n=1)
        hint = f" — did you mean '{close[0]}'?" if close else ""
        logger.error("'{}' is not set{}", dotted, hint)
        return ExitCode.VALIDATION_ERROR.value
    print(f"{dotted} = {_short(result.value)}")
    for layer in result.layers:
        where = f"   {layer.at}" if layer.at else ""
        print(f"  {layer.name:<28} {_short(layer.value)}{where}")
    return ExitCode.SUCCESS.value


def _short(value: Any) -> str:
    import json

    text = json.dumps(value, default=str, ensure_ascii=False)
    return text if len(text) <= 100 else text[:97] + "..."


def _diff(root: Path, parsed_args) -> int:
    from ducta.setting.project import inspect

    a, b = _env(parsed_args.env_a), _env(parsed_args.env_b)
    changes = inspect.diff_trees(inspect.resolved_tree(root, a), inspect.resolved_tree(root, b))
    if not changes:
        print(f"{parsed_args.env_a} and {parsed_args.env_b} resolve to the same project")
        return ExitCode.SUCCESS.value
    for path, before, after in changes:
        left = "(not set)" if before is inspect.MISSING else _short(before)
        right = "(not set)" if after is inspect.MISSING else _short(after)
        print(f"{path}: {left} -> {right}")
    return ExitCode.SUCCESS.value


def _convert(root: Path, parsed_args) -> int:
    from ducta.setting.project import inspect

    written = inspect.convert_project(root, Path(parsed_args.out), parsed_args.to_format)
    logger.success(
        "{} file(s) written to {} as {}",
        len(written),
        Path(parsed_args.out).resolve(),
        parsed_args.to_format,
    )
    return ExitCode.SUCCESS.value
