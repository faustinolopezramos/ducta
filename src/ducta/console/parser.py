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

import argparse
import difflib
import re
import sys
from typing import NoReturn

HELP_BASE_PATH = (
    "Project directory (default: the current directory or its nearest parent holding ducta.yaml)"
)
HELP_PIPELINE_NAME = "Pipeline name"
HELP_PIPELINE_NAME_TO_EXECUTE = "Pipeline name to execute"
HELP_CONFIG_FILE = (
    "ducta.yaml, or any file or directory inside the project "
    "(default: the project containing the current directory)"
)


_INVALID_CHOICE = re.compile(r"invalid choice: '([^']*)' \(choose from (.*)\)")


class _SuggestingParser(argparse.ArgumentParser):
    """``ArgumentParser`` that answers a mistyped subcommand with the one it is closest to.

    argparse's own message lists every choice, which for ``ducta`` is twelve names and
    leaves the reader to find the typo. Subparsers are created with their parent's class,
    so ``ducta config valdiate`` is covered too.
    """

    def error(self, message: str) -> NoReturn:
        commands = self._subcommands()
        if commands and message.startswith("the following arguments are required"):
            # `ducta config` alone said "required: config_command", a name
            # from the code. Say which commands there are instead.
            width = max(len(name) for name in commands) + 3
            lines = [f"{self.prog}: which command?", ""]
            lines += [f"  {name.ljust(width)}{text}" for name, text in commands.items()]
            lines += ["", f"Run `{self.prog} <command> --help` for its options."]
            self.exit(2, "\n".join(lines) + "\n")
        found = _INVALID_CHOICE.search(message)
        if found:
            typed = found.group(1)
            choices = re.findall(r"'([^']*)'", found.group(2))
            close = difflib.get_close_matches(typed, choices, n=1, cutoff=0.6)
            if close:
                message = f"unknown command '{typed}'. Did you mean '{close[0]}'?"
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n")

    def _subcommands(self) -> "dict[str, str]":
        """This parser's subcommands and their one-line help, if it has any."""
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction):
                helps = {a.dest: a.help or "" for a in action._choices_actions}
                return {name: helps.get(name, "") for name in action.choices}
        return {}


#: ``ducta --help``: the commands by what they are for, each with one line.
#: The same line is the command's summary wherever argparse lists it.
COMMAND_GROUPS = (
    (
        "Essentials",
        (
            ("list", "Show the project's pipelines"),
            ("check", "Validate the project without running it"),
            ("start", "Run a batch, ML or hybrid pipeline"),
            ("stream", "Run, inspect and stop a streaming pipeline"),
        ),
    ),
    (
        "Get started",
        (
            ("init", "Create a project (init project) or a database connection"),
            ("template", "Create a project from a named template"),
        ),
    ),
    (
        "Intents",
        (
            ("intent", "Write an intent and see whether its code still answers it"),
            ("compile", "Prove an intent's code (--verify), or write its stub (--stub)"),
        ),
    ),
    (
        "Inspect",
        (
            ("config", "Validate, list, show, explain, diff and convert the project"),
            ("certify", "List, show, verify and compare run certificates"),
            ("quality", "Run data quality checks and read their reports"),
            ("profile", "Propose the checks a data file already satisfies"),
        ),
    ),
    (
        "MLOps",
        (
            ("experiment", "List and compare tracked experiments and runs"),
            ("model", "List, show, promote and clean up registered models"),
        ),
    ),
    (
        "AI assistants",
        (("skill", "Install Ducta's skill for AI assistants"),),
    ),
    (
        "Moved to ducta-ai",
        (
            ("ai", "Drafting with a model: ducta-ai (pip install ducta-ai)"),
            ("ui", "The web app: ducta-ai ui"),
            ("server", "The API server: ducta-ai server"),
        ),
    ),
)

#: The simplest thing each group does in ``ducta --help``: one command, or a tuple of
#: them (shown on one line). A test parses each one, so they cannot drift from the
#: real options.
GROUP_EXAMPLES = {
    "Essentials": ("ducta list", "ducta check -e dev", "ducta start -e dev -p etl"),
    "Get started": "ducta init project --name sales",
    "Intents": ("ducta intent new daily_sales", "ducta compile --verify daily_sales"),
    "Inspect": "ducta config show -e dev",
    "MLOps": "ducta experiment list -e dev",
    "AI assistants": "ducta skill install",
    "Moved to ducta-ai": "ducta ui",
}


def group_examples(group: str) -> "tuple[str, ...]":
    """The example commands of a help group, always as a tuple."""
    example = GROUP_EXAMPLES[group]
    return (example,) if isinstance(example, str) else tuple(example)


def example_line(group: str) -> str:
    """How a group's examples read in ``ducta --help``."""
    return "  ·  ".join(group_examples(group))


_GLOBAL_OPTIONS = (
    ("-h, --help", "Show this help"),
    ("-V, --version", "Show the version"),
    ("-v, --verbose", "Debug log lines too"),
    ("-q, --quiet", "Errors only"),
)


#: The short forms `start` has always had, given to every command with the option:
#: `ducta config validate -e dev` was "unrecognized arguments".
_SHORT_ALIASES = {"--env": "-e", "--pipeline": "-p"}


def _add_short_aliases(parser: argparse.ArgumentParser) -> None:
    """Add ``-e``/``-p`` wherever ``--env``/``--pipeline`` exist and the letter is free."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in set(action.choices.values()):
                _add_short_aliases(sub)
            continue
        for long, short in _SHORT_ALIASES.items():
            if long in action.option_strings and short not in parser._option_string_actions:
                action.option_strings = [short, *action.option_strings]
                parser._option_string_actions[short] = action


#: Commands that moved to ducta-ai (0.4.0): they take anything and say where they went.
MOVED_SUBCOMMANDS = ("ai", "ui", "server")


class _DuctaParser(_SuggestingParser):
    """The top-level parser: its help lists the commands by group."""

    def parse_args(self, args=None, namespace=None):  # type: ignore[override]
        """A moved command keeps whatever follows it unparsed (``ducta ui --port 9``):
        argparse cannot hand arguments starting with ``-`` to a catch-all positional."""
        argv = list(sys.argv[1:] if args is None else args)
        first = next((k for k, a in enumerate(argv) if not a.startswith("-")), None)
        if first is not None and argv[first] in MOVED_SUBCOMMANDS:
            parsed = super().parse_args(argv[: first + 1], namespace)
            parsed.moved_args = argv[first + 1 :]
            return parsed
        return super().parse_args(args, namespace)

    def format_help(self) -> str:
        if self.prog != "ducta":
            return super().format_help()  # a subcommand's own help
        width = max(len(name) for _, cmds in COMMAND_GROUPS for name, _ in cmds) + 3
        lines = [
            "usage: ducta [-h] [-V] [-v] [-q] <command> [options]",
            "",
            "Ducta: data pipelines you can run, check and prove.",
        ]
        for group, commands in COMMAND_GROUPS:
            lines += ["", f"{group}:"]
            lines += [f"  {name.ljust(width)}{summary}" for name, summary in commands]
            if group in GROUP_EXAMPLES:
                lines.append(f"  {'e.g.'.ljust(width)}{example_line(group)}")
        opt_width = max(len(flag) for flag, _ in _GLOBAL_OPTIONS) + 3
        lines += ["", "Options:"]
        lines += [f"  {flag.ljust(opt_width)}{text}" for flag, text in _GLOBAL_OPTIONS]
        lines += [
            "",
            "Run `ducta <command> --help` for a command's options.",
            "Docs: https://ducta.readthedocs.io/",
            "",
        ]
        return "\n".join(lines)


class UnifiedArgumentParser:
    """Unified argument parser for all Ducta CLI commands."""

    @staticmethod
    def create() -> argparse.ArgumentParser:
        """Create configured argument parser with subcommands."""
        parser = _DuctaParser(
            prog="ducta",
            description="Ducta: data pipelines you can run, check and prove.",
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )

        parser.add_argument("-V", "--version", action="store_true", help="Show the version")
        parser.add_argument(
            "-v",
            "--verbose",
            action="store_true",
            help="Debug log lines too",
        )
        parser.add_argument("-q", "--quiet", action="store_true", help="Errors only")

        subparsers = parser.add_subparsers(
            dest="subcommand", metavar="<command>", help="Command", required=False
        )

        UnifiedArgumentParser._add_list_subcommand(subparsers)
        UnifiedArgumentParser._add_check_subcommand(subparsers)
        UnifiedArgumentParser._add_start_subcommand(subparsers)
        UnifiedArgumentParser._add_stream_subcommand(subparsers)
        UnifiedArgumentParser._add_template_subcommand(subparsers)
        UnifiedArgumentParser._add_config_subcommand(subparsers)
        UnifiedArgumentParser._add_quality_subcommand(subparsers)
        UnifiedArgumentParser._add_experiment_subcommand(subparsers)
        UnifiedArgumentParser._add_model_subcommand(subparsers)
        UnifiedArgumentParser._add_init_subcommand(subparsers)
        UnifiedArgumentParser._add_certify_subcommand(subparsers)
        UnifiedArgumentParser._add_intent_subcommand(subparsers)
        UnifiedArgumentParser._add_compile_subcommand(subparsers)
        UnifiedArgumentParser._add_moved_subcommands(subparsers)
        UnifiedArgumentParser._add_skill_subcommand(subparsers)

        summaries = {name: text for _, cmds in COMMAND_GROUPS for name, text in cmds}
        for action in subparsers._choices_actions:
            action.help = summaries.get(action.dest, action.help)
        _add_short_aliases(parser)

        return parser

    @staticmethod
    def _add_discovery_args(parser: argparse.ArgumentParser) -> None:
        """``--base-path``: where to look for the project (default: the current
        directory, then its parents)."""
        parser.add_argument("--base-path", help=HELP_BASE_PATH)

    @staticmethod
    def _add_list_args(parser: argparse.ArgumentParser) -> None:
        """Options of ``config list-pipelines`` and of its shortcut ``list``."""
        parser.add_argument("--env", help="Environment to use for listing")
        parser.add_argument(
            "--filter",
            dest="filter_pattern",
            default=None,
            help="Filter pipelines by name (case-insensitive substring match)",
        )
        parser.add_argument(
            "--output-format",
            dest="output_format",
            choices=["table", "json", "list"],
            default="table",
            help="Output format: table (default), json, or list",
        )

    @staticmethod
    def _add_validate_args(parser: argparse.ArgumentParser) -> None:
        """Options of ``config validate`` and of its shortcut ``check``."""
        parser.add_argument(
            "--pipeline",
            default=None,
            help="Pipeline to validate (default: all pipelines)",
        )
        parser.add_argument("--env", help="Environment to use")
        UnifiedArgumentParser._add_output_format_arg(
            parser,
            "json: one JSON document on stdout — every problem with its file, line, node "
            "and suggested fix — for CI and AI assistants",
        )

    @staticmethod
    def _add_list_subcommand(subparsers):
        """``ducta list``: ``config list-pipelines``, one word shorter."""
        list_parser = subparsers.add_parser(
            "list",
            help="Show the project's pipelines",
            description="Show the project's pipelines (the same as `ducta config list-pipelines`).",
        )
        list_parser.set_defaults(config_command="list-pipelines")
        UnifiedArgumentParser._add_discovery_args(list_parser)
        UnifiedArgumentParser._add_list_args(list_parser)

    @staticmethod
    def _add_check_subcommand(subparsers):
        """``ducta check``: ``config validate``, one word shorter."""
        check_parser = subparsers.add_parser(
            "check",
            help="Validate the project without running it",
            description=(
                "Import node functions, check signatures, and resolve I/O keys without "
                "running Spark; reports every configuration error up front "
                "(the same as `ducta config validate`)."
            ),
        )
        check_parser.set_defaults(config_command="validate")
        UnifiedArgumentParser._add_discovery_args(check_parser)
        UnifiedArgumentParser._add_validate_args(check_parser)

    @staticmethod
    def _add_output_format_arg(parser: argparse.ArgumentParser, help_text: str) -> None:
        parser.add_argument(
            "--output-format", choices=["rich", "json"], default="rich", help=help_text
        )

    @staticmethod
    def _add_mlops_resolution_args(parser: argparse.ArgumentParser, pipeline_help: str) -> None:
        """``--storage-path``/``--env``/``--pipeline``: MLOps resolution group
        shared by ``experiment list``, ``model promote`` and ``model gc``.
        *pipeline_help* carries each subcommand's own full ``--pipeline`` help
        text, which differs in its closing clause."""
        parser.add_argument(
            "--storage-path",
            help="MLOps storage path (Optional, auto-discovered by default)",
            default=None,
        )
        parser.add_argument(
            "--env",
            help="Project environment to resolve the storage path from "
            "(e.g. dev, prod) — auto-discovery requires this",
            default=None,
        )
        parser.add_argument("--pipeline", help=pipeline_help, default=None)

    @staticmethod
    def _add_start_subcommand(subparsers):
        start_parser = subparsers.add_parser(
            "start",
            help="Start pipelines directly",
            description=(
                "Run a pipeline, and the pipelines it depends on, directly and "
                "without orchestration."
            ),
            usage="ducta start -e ENV -p PIPELINE [options]",
        )

        # Grouped by how often they are needed; every option keeps its name and meaning.
        common = start_parser.add_argument_group("Common")
        common.add_argument(
            "--env",
            "-e",
            default="base",
            help="Environment: base (default), dev, sandbox, prod or sandbox_<developer>",
        )
        common.add_argument("--pipeline", "-p", help="Pipeline to run (see: ducta list)")
        common.add_argument("--node", "-n", help="Run only this node")
        common.add_argument(
            "--dry-run", action="store_true", help="Show what would run, execute nothing"
        )
        common.add_argument(
            "--validate-only",
            action="store_true",
            help="Check the configuration, execute nothing",
        )
        common.add_argument(
            "--sanity-only",
            action="store_true",
            help="Check every node's inputs, execute nothing",
        )
        UnifiedArgumentParser._add_discovery_args(common)

        reruns = start_parser.add_argument_group("Dates and re-runs")
        reruns.add_argument("--start-date", help="First day to process (YYYY-MM-DD)")
        reruns.add_argument("--end-date", help="Last day to process (YYYY-MM-DD)")
        reruns.add_argument(
            "--reuse-upstream",
            action="store_true",
            help="In a depends_on chain, skip upstream pipelines whose outputs are "
            "already materialized (reads them from disk instead of recomputing)",
        )
        reruns.add_argument(
            "--rerun-all",
            action="store_true",
            help="Re-run the whole depends_on chain, ignoring chain reuse",
        )

        streaming = start_parser.add_argument_group("Streaming and hybrid pipelines")
        streaming.add_argument(
            "--mode",
            "-m",
            choices=["sync", "async"],
            default="async",
            help="Either way the command runs while the queries do: 'async' (default) "
            "reports their status and stops them on Ctrl+C; 'sync' waits inside the engine",
        )

        tuning = start_parser.add_argument_group(
            "ML tuning (ML pipelines only)",
            "How the search options combine is explained in the documentation: "
            "https://ducta.readthedocs.io/ (CLI usage, ML tuning).",
        )
        tuning.add_argument("--model-version", help="Model version")
        tuning.add_argument("--hyperparams", help="Hyperparameters as a JSON string")
        tuning.add_argument(
            "--sweep",
            help="Grid file (YAML/JSON): one run per combination, tagged with one sweep_id",
        )
        tuning.add_argument(
            "--search",
            action="store_true",
            help="Search with the strategy in the pipeline's hyperparams_config "
            "(grid, random or bayesian)",
        )
        tuning.add_argument(
            "--search-metric",
            help="Metric to optimize (default: hyperparams_config.objective.metric); "
            "use a validation metric, not a test one",
        )
        tuning.add_argument(
            "--search-trials",
            type=int,
            help="Trial budget for random and bayesian search (overrides n_trials)",
        )
        tuning.add_argument(
            "--no-sweep-reuse",
            action="store_true",
            help="Recompute every node on each trial instead of reusing upstream nodes",
        )
        tuning.add_argument(
            "--sweep-parallel",
            type=int,
            default=1,
            metavar="N",
            help="Run N trials at once, each in its own process",
        )
        tuning.add_argument(
            "--max-sweep-size",
            type=int,
            default=None,
            metavar="N",
            help="Largest grid a --sweep or --search may expand to (default: 50)",
        )

        logging_group = start_parser.add_argument_group("Logging")
        logging_group.add_argument(
            "--log-level",
            default="INFO",
            choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
            help="Logging level",
        )
        logging_group.add_argument("--log-file", help="Custom log file path")
        # Also accepted before the command (`ducta -v start …`). SUPPRESS keeps an
        # absent flag here from overwriting one given there.
        logging_group.add_argument(
            "-v",
            "--verbose",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Debug log lines too",
        )
        logging_group.add_argument(
            "-q",
            "--quiet",
            action="store_true",
            default=argparse.SUPPRESS,
            help="Errors only",
        )

    @staticmethod
    def _add_stream_subcommand(subparsers):
        stream_parser = subparsers.add_parser(
            "stream",
            help="Manage streaming pipelines",
            description="Manage real-time streaming pipelines",
        )
        stream_subparsers = stream_parser.add_subparsers(
            dest="stream_command", help="Streaming commands", required=True
        )

        run_parser = stream_subparsers.add_parser(
            "run",
            help="Run streaming pipeline",
            description="Start a streaming pipeline and keep it running in this terminal. "
            "It prints what each node reads and writes, then a table of rows per second "
            "every 30 s and whenever a node changes state. Ctrl+C stops the queries after "
            "their current batch and prints a closing summary. `ducta stream plan` shows "
            "what would start without starting it.",
        )
        run_parser.add_argument("--config", "-c", help=HELP_CONFIG_FILE)
        run_parser.add_argument("--pipeline", "-p", required=True, help="Pipeline name to execute")
        run_parser.add_argument(
            "--env",
            "-e",
            default="base",
            help="Execution environment (base, dev, prod, …)",
        )
        run_parser.add_argument(
            "--mode",
            "-m",
            default="async",
            choices=["sync", "async"],
            help="Either way the command runs while the queries do (they live in its "
            "process): 'async' (default) reports their status and stops them on Ctrl+C; "
            "'sync' waits inside the engine",
        )
        # Still accepted (an ML node inside a hybrid pipeline), but not offered: they mean
        # nothing for a plain stream.
        run_parser.add_argument("--model-version", help=argparse.SUPPRESS)
        run_parser.add_argument("--hyperparams", help=argparse.SUPPRESS)
        run_parser.add_argument(
            "--transforms-module",
            nargs="*",
            default=[],
            metavar="MODULE",
            dest="transforms_module",
            help="Python module path(s) to import before starting the pipeline. Each module must expose a register_transforms(registry) function. Example: src.streaming_fraud_realtime",
        )

        plan_parser = stream_subparsers.add_parser(
            "plan",
            help="Show what a streaming pipeline would do, without starting it",
            description="Resolve a streaming pipeline and print, per node, what it reads, "
            "what it writes, how often it fires and where its checkpoint will be, and what "
            "would stop it: a transform that is not registered, a source path that does not "
            "exist, two nodes sharing a checkpoint, an invalid node. Starts no Spark; exits "
            "non-zero when there are errors.",
        )
        plan_parser.add_argument("--config", "-c", help=HELP_CONFIG_FILE)
        plan_parser.add_argument("--pipeline", "-p", required=True, help="Pipeline name to plan")
        plan_parser.add_argument(
            "--env", "-e", default="base", help="Execution environment (base, dev, prod, …)"
        )
        plan_parser.add_argument(
            "--transforms-module",
            nargs="*",
            default=[],
            metavar="MODULE",
            dest="transforms_module",
            help="Python module path(s) to import before checking transforms, as for `stream run`",
        )
        plan_parser.add_argument(
            "--output-format",
            dest="output_format",
            default="table",
            choices=["table", "json"],
            help="Output format",
        )

        status_parser = stream_subparsers.add_parser(
            "status", help="Check streaming pipeline status"
        )
        status_parser.add_argument("--config", "-c", help=HELP_CONFIG_FILE)
        status_parser.add_argument("--env", "-e", default="base", help="Execution environment")
        status_parser.add_argument("--execution-id", "-i", help="Specific execution ID to check")
        status_parser.add_argument(
            "--output-format",
            "-f",
            dest="format",
            default="table",
            choices=["table", "json"],
            help="Output format",
        )

        stop_parser = stream_subparsers.add_parser("stop", help="Stop streaming pipeline")
        stop_parser.add_argument("--config", "-c", help=HELP_CONFIG_FILE)
        stop_parser.add_argument("--env", "-e", default="base", help="Execution environment")
        stop_parser.add_argument("--execution-id", "-i", required=True, help="Execution ID to stop")
        stop_parser.add_argument(
            "--timeout",
            "-t",
            type=int,
            default=60,
            help="Seconds to wait for each query to stop gracefully (default: 60); "
            "under 5 stops them at once",
        )

    @staticmethod
    def _add_template_subcommand(subparsers):
        template_parser = subparsers.add_parser(
            "template",
            help="Generate project templates",
            description="Generate Ducta project templates and boilerplate code",
        )
        template_parser.add_argument("--template", help="Template type to generate")
        template_parser.add_argument("--project-name", help="Project name for template")
        template_parser.add_argument("--output-path", help="Output path for generated files")
        template_parser.add_argument(
            "--sandbox-developers",
            nargs="*",
            help="List of developer names for sandbox environments",
        )
        template_parser.add_argument(
            "--format",
            dest="config_format",
            choices=["yaml", "toml", "json"],
            default="yaml",
            help=(
                "Format of ducta, catalog and pipeline files (default: yaml, which keeps "
                "the explanatory comments; toml and json are the same project without them)"
            ),
        )
        template_parser.add_argument(
            "--no-sample-code",
            action="store_true",
            help="Do not include sample code in generated template",
        )
        template_parser.add_argument(
            "--list-templates", action="store_true", help="List available templates"
        )
        template_parser.add_argument(
            "--evidence-level",
            choices=["off", "record", "required", "signed"],
            default="record",
            help=(
                "How much evidence each run must leave (written to global_config): "
                "off = no certificate; record = certificate, a write failure only warns "
                "(default); required = a run without its certificate fails; signed = "
                "required + HMAC signature, preflight fails without DUCTA_CERTIFICATE_KEY"
            ),
        )

    @staticmethod
    def _add_config_subcommand(subparsers):
        config_parser = subparsers.add_parser(
            "config",
            help="Manage configuration",
            description="Manage Ducta configuration and discovery",
        )
        config_subparsers = config_parser.add_subparsers(
            dest="config_command", help="Configuration commands", required=True
        )

        list_pipelines_parser = config_subparsers.add_parser(
            "list-pipelines", help="List available pipelines"
        )
        UnifiedArgumentParser._add_list_args(list_pipelines_parser)

        pipeline_info_parser = config_subparsers.add_parser(
            "pipeline-info", help="Show pipeline information"
        )
        pipeline_info_parser.add_argument("--pipeline", required=True, help=HELP_PIPELINE_NAME)
        pipeline_info_parser.add_argument("--env", help="Environment to use")

        validate_parser = config_subparsers.add_parser(
            "validate",
            help="Preflight-validate pipeline config before executing",
            description=(
                "Import node functions, check signatures, and resolve I/O keys without "
                "running Spark. Reports every configuration error up front."
            ),
        )
        UnifiedArgumentParser._add_validate_args(validate_parser)

        show_parser = config_subparsers.add_parser(
            "show",
            help="Print the project as it resolves for an environment",
            description=(
                "The project after templates (extends), defaults and the environment's "
                "overrides are applied: what Ducta actually runs. Use --format to read it "
                "as YAML, TOML or JSON."
            ),
        )
        show_parser.add_argument("--env", help="Environment to resolve (default: the base project)")
        show_parser.add_argument(
            "--pipeline", default=None, help="Only this pipeline and the datasets it touches"
        )
        show_parser.add_argument(
            "--format",
            dest="output_format",
            choices=["yaml", "toml", "json"],
            default="yaml",
            help="Output format (default: yaml)",
        )
        show_parser.add_argument(
            "--engine",
            action="store_true",
            help="Print the five documents the engine reads instead of the project's shape",
        )
        show_parser.add_argument(
            "--ml",
            action="store_true",
            help=(
                "What each ML node will be given: its split and where it was declared, "
                "whether it must apply it, its merged hyperparameters and model version"
            ),
        )
        show_parser.add_argument(
            "--quality",
            action="store_true",
            help=(
                "What each node checks: per input the block that applies (input_checks, "
                "contract or ML default), per output its checks and gate, each with its file"
            ),
        )

        explain_parser = config_subparsers.add_parser(
            "explain",
            help="Say where one setting's value comes from",
            description=(
                "Follows a value through the file, the pipeline template, defaults and the "
                "environment's overrides, with the file and line of each step."
            ),
        )
        explain_parser.add_argument(
            "path",
            help="e.g. settings.max_parallel_nodes or pipelines.etl.nodes.load.retry",
        )
        explain_parser.add_argument("--env", help="Environment to resolve (default: base)")

        diff_parser = config_subparsers.add_parser(
            "diff", help="Show what differs between two environments"
        )
        diff_parser.add_argument("env_a", help="First environment (use 'base' for none)")
        diff_parser.add_argument("env_b", help="Second environment")

        convert_parser = config_subparsers.add_parser(
            "convert",
            help="Write the project's configuration files in another format",
            description=(
                "Rewrites ducta, catalog, pipelines/ and templates/ as YAML, TOML or JSON "
                "in a new directory. Comments are not carried over; your Python and data "
                "are not copied."
            ),
        )
        convert_parser.add_argument(
            "--to", dest="to_format", choices=["yaml", "toml", "json"], required=True
        )
        convert_parser.add_argument("--out", required=True, help="New directory to write into")

        schema_parser = config_subparsers.add_parser(
            "schema", help="Print (or write) the JSON Schema of the format-2 configuration files"
        )
        schema_parser.add_argument(
            "--out", default=None, help="Directory to write project/catalog/pipeline.json into"
        )

        UnifiedArgumentParser._add_discovery_args(config_parser)
        # Also after the subcommand (`ducta config validate --base-path p`), as
        # every other command takes it. SUPPRESS keeps the subcommand's absent
        # option from overwriting a value given before it.
        for name, sub in config_subparsers.choices.items():
            if name != "schema":
                sub.add_argument("--base-path", help=HELP_BASE_PATH, default=argparse.SUPPRESS)

    @staticmethod
    def _add_quality_subcommand(subparsers):
        profile_parser = subparsers.add_parser(
            "profile",
            help="Assay a dataset and propose the quality spec it already satisfies",
            description=(
                "Measure a dataset and emit a reviewable spec derived from what is "
                "actually in it, instead of requiring the thresholds to be known in "
                "advance. Runs standalone on a file: no project, no DAG, no Spark."
            ),
        )
        profile_parser.add_argument("--input", "-i", required=True, help="Path to the data file")
        profile_parser.add_argument(
            "--format",
            "-f",
            default="parquet",
            choices=["parquet", "csv", "json"],
            help="Input file format (default: parquet)",
        )
        profile_parser.add_argument(
            "--output",
            "-o",
            help="Write the proposed spec here (default: print it to stdout)",
        )
        profile_parser.add_argument(
            "--force",
            action="store_true",
            help="Replace --output if it already exists (default: refuse)",
        )
        profile_parser.add_argument(
            "--strictness",
            default="balanced",
            choices=["strict", "balanced", "lax"],
            help="How close the proposed bounds sit to what was observed (default: balanced)",
        )
        profile_parser.add_argument(
            "--sample-rows",
            type=int,
            help="Measure columns from a sample of at most N rows (row count stays exact)",
        )
        profile_parser.add_argument(
            "--dataset-name",
            help="Name for the dataset in the spec (default: the file stem)",
        )
        UnifiedArgumentParser._add_output_format_arg(
            profile_parser, help_text="How to render the profile (default: rich)"
        )

        quality_parser = subparsers.add_parser(
            "quality",
            help="Manage data quality checks",
            description="Run, inspect, and validate Ducta data quality checks",
        )
        quality_subparsers = quality_parser.add_subparsers(
            dest="quality_command", help="Quality commands", required=True
        )

        quality_subparsers.add_parser(
            "list", help="List all registered quality checks (built-in and custom)"
        )

        run_qp = quality_subparsers.add_parser(
            "run", help="Run quality checks standalone on a data file"
        )
        run_qp.add_argument("--input", "-i", required=True, help="Path to input data file")
        run_qp.add_argument(
            "--format",
            "-f",
            default="parquet",
            choices=["parquet", "csv", "json"],
            help="Input file format (default: parquet)",
        )
        run_qp.add_argument(
            "--config",
            "-c",
            required=True,
            help="Path to a TOML/YAML file with check config (checks table)",
        )
        run_qp.add_argument("--fail-fast", action="store_true", help="Stop on first failing check")
        UnifiedArgumentParser._add_output_format_arg(
            run_qp, help_text="Report output format (default: rich)"
        )

        report_qp = quality_subparsers.add_parser(
            "report", help="Show stored quality reports for a dataset"
        )
        report_qp.add_argument(
            "--dataset", "-d", required=True, help="Dataset name whose reports to display"
        )
        report_qp.add_argument(
            "--workspace",
            "-w",
            default=".",
            help="Workspace root path (default: current directory)",
        )
        report_qp.add_argument(
            "--run-id", "-r", help="Specific run ID to display (default: latest)"
        )
        report_qp.add_argument(
            "--all",
            dest="all_reports",
            action="store_true",
            help="List all stored run IDs for the dataset",
        )
        UnifiedArgumentParser._add_output_format_arg(
            report_qp, help_text="Report output format (default: rich)"
        )
        report_qp.add_argument(
            "--env",
            "-e",
            help="Environment to resolve the project's real quality.output "
            "storage from (base, dev, sandbox, prod, ...), instead of the "
            "standalone --workspace/.quality convention used by "
            "'ducta quality run'. Reads reports a real pipeline run persisted.",
        )
        report_qp.add_argument(
            "--pipeline",
            "-p",
            help="Pipeline name the report was recorded under (as named in "
            "config/pipelines, e.g. 'golden.transformation'). A report saved "
            "by a real pipeline run is scoped under its pipeline name, not "
            "the standalone default — omitting this when --env is a real "
            "project looks in the wrong place and reports no reports found.",
        )
        report_qp.add_argument("--base-path", help=HELP_BASE_PATH)

        trend_qp = quality_subparsers.add_parser(
            "trend", help="Show score time-series for a dataset"
        )
        trend_qp.add_argument("--dataset", "-d", required=True, help="Dataset name")
        trend_qp.add_argument(
            "--workspace", "-w", default=".", help="Workspace root path (default: .)"
        )
        trend_qp.add_argument(
            "--last",
            "-n",
            type=int,
            default=20,
            dest="last_n",
            help="Number of recent scores to show (default: 20)",
        )
        UnifiedArgumentParser._add_output_format_arg(
            trend_qp, help_text="Output format (default: rich)"
        )
        trend_qp.add_argument(
            "--env",
            "-e",
            help="Environment to resolve the project's real quality.output "
            "storage from, instead of the standalone --workspace convention.",
        )
        trend_qp.add_argument(
            "--pipeline",
            "-p",
            help="Pipeline name the score history was recorded under (see "
            "'ducta quality report --help'). Omitting this when --env is a "
            "real project looks in the wrong place and reports no history.",
        )
        trend_qp.add_argument("--base-path", help=HELP_BASE_PATH)

        score_qp = quality_subparsers.add_parser(
            "score", help="Show composite pipeline quality score for a run"
        )
        score_qp.add_argument(
            "--run-id", "-r", required=True, dest="run_id", help="Pipeline run ID"
        )
        score_qp.add_argument(
            "--workspace", "-w", default=".", help="Workspace root path (default: .)"
        )
        UnifiedArgumentParser._add_output_format_arg(
            score_qp, help_text="Output format (default: rich)"
        )
        score_qp.add_argument(
            "--env",
            "-e",
            help="Environment to resolve the project's real quality.output "
            "storage from, instead of the standalone --workspace convention.",
        )
        score_qp.add_argument("--base-path", help=HELP_BASE_PATH)

        validate_qp = quality_subparsers.add_parser(
            "validate-config", help="Validate quality config for a node without executing"
        )
        validate_qp.add_argument(
            "--node", "-n", required=True, help="Node name whose quality config to validate"
        )
        validate_qp.add_argument(
            "--env", "-e", default="base", help="Environment whose configuration to check"
        )
        validate_qp.add_argument("--base-path", help=HELP_BASE_PATH)

    @staticmethod
    def _add_experiment_subcommand(subparsers):
        exp_parser = subparsers.add_parser(
            "experiment",
            help="Manage MLOps experiments",
            description="List, inspect and compare MLOps experiment tracking data",
        )
        exp_sub = exp_parser.add_subparsers(
            dest="experiment_command", help="Experiment commands", required=True
        )
        list_p = exp_sub.add_parser("list", help="List recent experiments")
        UnifiedArgumentParser._add_mlops_resolution_args(
            list_p,
            pipeline_help="Pipeline name (schema.pipeline) to resolve a per-pipeline "
            "storage path — matches how a real run resolves its own path when "
            "no global 'mlops_path' override is set. Omit to look at the "
            "environment's shared/default MLOps directory instead.",
        )
        list_p.add_argument(
            "--limit",
            type=int,
            help="Maximum number of experiments to show (default: all)",
            default=None,
        )

        pipeline_help = (
            "Pipeline name (schema.pipeline) to resolve a per-pipeline storage path — "
            "matches how a real run resolves its own path when no global 'mlops_path' "
            "override is set."
        )
        runs_p = exp_sub.add_parser("runs", help="List the runs of one experiment")
        runs_p.add_argument("experiment_id", help="Experiment id (see `experiment list`)")
        UnifiedArgumentParser._add_mlops_resolution_args(runs_p, pipeline_help=pipeline_help)
        runs_p.add_argument(
            "--status",
            choices=["running", "completed", "failed", "scheduled"],
            help="Only runs in this status",
            default=None,
        )
        runs_p.add_argument(
            "--limit", type=int, help="Maximum number of runs (newest first)", default=None
        )
        UnifiedArgumentParser._add_output_format_arg(
            runs_p, "Output format: a text table or JSON (default: rich)"
        )

        show_p = exp_sub.add_parser("show", help="Show one run: parameters, metrics, artifacts")
        show_p.add_argument("run_id", help="Run id, or a unique prefix of it")
        UnifiedArgumentParser._add_mlops_resolution_args(show_p, pipeline_help=pipeline_help)
        UnifiedArgumentParser._add_output_format_arg(
            show_p, "Output format: text or JSON (default: rich)"
        )

        cmp_p = exp_sub.add_parser("compare", help="Compare the parameters and metrics of runs")
        cmp_p.add_argument("run_ids", nargs="+", help="Two or more run ids (or unique prefixes)")
        UnifiedArgumentParser._add_mlops_resolution_args(cmp_p, pipeline_help=pipeline_help)
        UnifiedArgumentParser._add_output_format_arg(
            cmp_p, "Output format: a text table or JSON (default: rich)"
        )
        cmp_p.add_argument(
            "--all",
            action="store_true",
            dest="show_internal",
            help="Also the parameters Ducta records itself (_code_hash, _environment_snapshot …)",
        )

    @staticmethod
    def _add_model_subcommand(subparsers):
        mod_parser = subparsers.add_parser(
            "model",
            help="Manage MLOps model registry",
            description="List, show, promote and garbage collect registered models",
        )
        mod_sub = mod_parser.add_subparsers(
            dest="model_command", help="Model commands", required=True
        )

        list_p = mod_sub.add_parser("list", help="List registered models, versions and stages")
        UnifiedArgumentParser._add_mlops_resolution_args(
            list_p,
            pipeline_help="Pipeline name (schema.pipeline) to resolve a per-pipeline "
            "storage path, as a run does when no global 'mlops_path' is set.",
        )

        show_p = mod_sub.add_parser(
            "show", help="Show one model version: stage, metrics, schema and lineage"
        )
        show_p.add_argument("name", help="Model name")
        show_p.add_argument(
            "--version", help="Model version (3 or v3); the newest when omitted", default=None
        )
        UnifiedArgumentParser._add_mlops_resolution_args(
            show_p,
            pipeline_help="Pipeline name (schema.pipeline) to resolve a per-pipeline "
            "storage path, as a run does when no global 'mlops_path' is set.",
        )

        prom_p = mod_sub.add_parser("promote", help="Promote a model version to a new stage")
        prom_p.add_argument("name", help="Model name")
        prom_p.add_argument(
            "version", help="Model version: the whole number the registry assigned (3 or v3)"
        )
        prom_p.add_argument(
            "stage", choices=["staging", "production", "archived"], help="Target stage"
        )
        UnifiedArgumentParser._add_mlops_resolution_args(
            prom_p,
            pipeline_help="Pipeline name (schema.pipeline) to resolve a per-pipeline "
            "storage path — matches how a real run resolves its own path when "
            "no global 'mlops_path' override is set.",
        )
        prom_p.add_argument(
            "--force",
            action="store_true",
            help="Bypass the promotion policy gate (the bypass is audit-logged)",
        )

        gc_p = mod_sub.add_parser("gc", help="Garbage collect old model versions")
        gc_p.add_argument(
            "--dry-run", action="store_true", help="Show what would be deleted without deleting"
        )
        UnifiedArgumentParser._add_mlops_resolution_args(
            gc_p,
            pipeline_help="Pipeline name (schema.pipeline) to resolve a per-pipeline "
            "storage path — matches how a real run resolves its own path when "
            "no global 'mlops_path' override is set. Omit to garbage-collect "
            "the environment's shared/default MLOps directory instead.",
        )

    @staticmethod
    def _add_init_subcommand(subparsers):
        init_parser = subparsers.add_parser(
            "init",
            help="Initialize pipeline components",
            description="Initialize Ducta pipeline components (ingestion, etc.)",
        )
        init_subparsers = init_parser.add_subparsers(
            dest="init_command", help="Init commands", required=True
        )

        project_parser = init_subparsers.add_parser(
            "project",
            help="Create a project with the recommended layout",
            description=(
                "Create a new Ducta project: ducta.<ext>, catalog/<layer>.<ext>, "
                "quality/profiles.<ext>, pipelines/<pipeline>.<ext> (one file per pipeline), "
                "the Python the nodes run, and the editor schemas. `ducta template` writes the same "
                "projects with every dataset in one catalog file (--layout single here)."
            ),
        )
        project_parser.add_argument("--name", required=True, help="Project name")
        project_parser.add_argument(
            "--type",
            dest="project_type",
            choices=["batch", "ml", "streaming", "hybrid"],
            default="batch",
            help="What the project does (default: batch, a bronze/silver/gold ETL)",
        )
        project_parser.add_argument(
            "--format",
            dest="config_format",
            choices=["yaml", "toml", "json"],
            default="yaml",
            help="Format of the configuration files (default: yaml, which keeps the comments)",
        )
        project_parser.add_argument(
            "--path", help="Directory to create (default: ./<name>; it must be empty or new)"
        )
        project_parser.add_argument(
            "--layout",
            choices=["split", "single"],
            default="split",
            help="split: catalog/ by layer + quality/profiles (default); single: one catalog file",
        )

        ing_parser = init_subparsers.add_parser(
            "ingestion",
            help="Manage database connections",
            description="Simple database connection management for Ducta ingestion",
        )
        ing_subparsers = ing_parser.add_subparsers(
            dest="ingestion_command", help="Ingestion commands", required=True
        )

        # Setup command
        ing_subparsers.add_parser(
            "setup",
            help="Setup a new database connection (interactive)",
            description="Interactive wizard to configure a new database connection",
        )

        # List command
        ing_subparsers.add_parser(
            "list",
            help="List all configured database connections",
        )

        # Test command
        test_parser = ing_subparsers.add_parser(
            "test",
            help="Test a database connection",
        )
        test_parser.add_argument("--source", required=True, help="Connection name to test")

        # Info command
        info_parser = ing_subparsers.add_parser(
            "info",
            help="Show connection details",
        )
        info_parser.add_argument("--source", required=True, help="Connection name to show")

    @staticmethod
    def _add_certify_subcommand(subparsers):
        certify_parser = subparsers.add_parser(
            "certify",
            help="Inspect and verify Run Certificates",
            description=(
                "Every terminating run writes a tamper-evident Run Certificate "
                "(${output_path}/${environment}/.ducta/runs/<run_id>/certificate.json "
                "by default). List, show, or verify them."
            ),
        )
        certify_subparsers = certify_parser.add_subparsers(
            dest="certify_command", help="Certificate commands", required=True
        )

        list_parser = certify_subparsers.add_parser("list", help="List run certificates")
        list_parser.add_argument(
            "--dir", help="Runs directory (default: resolved per environment from config)"
        )
        list_parser.add_argument(
            "--env", help="Environment to scope the search to (default: search all environments)"
        )

        show_parser = certify_subparsers.add_parser(
            "show", help="Show a certificate (human-readable by default)"
        )
        show_parser.add_argument("--run-id", required=True, help="Run id (or a unique prefix)")
        show_parser.add_argument(
            "--dir", help="Runs directory (default: resolved per environment from config)"
        )
        show_parser.add_argument(
            "--env", help="Environment to scope the search to (default: search all environments)"
        )
        show_parser.add_argument(
            "--json", action="store_true", help="Print the full certificate as raw JSON"
        )

        verify_parser = certify_subparsers.add_parser(
            "verify",
            help="Verify a certificate (tamper check, optionally re-run to prove reproducibility)",
        )
        verify_parser.add_argument("--run-id", required=True, help="Run id (or a unique prefix)")
        verify_parser.add_argument(
            "--dir", help="Runs directory (default: resolved per environment from config)"
        )
        verify_parser.add_argument(
            "--env", help="Environment to scope the search to (default: search all environments)"
        )
        verify_parser.add_argument(
            "--reproduce",
            action="store_true",
            help="Re-run the pipeline and confirm every output reproduces the certificate",
        )
        verify_parser.add_argument("--start-date", help="Start date for the reproduction run")
        verify_parser.add_argument("--end-date", help="End date for the reproduction run")

        diff_parser = certify_subparsers.add_parser(
            "diff", help="Compare two run certificates (config, outputs, quality)"
        )
        diff_parser.add_argument("run_a", help="First run id (or a unique prefix)")
        diff_parser.add_argument("run_b", help="Second run id (or a unique prefix)")
        diff_parser.add_argument(
            "--dir", help="Runs directory (default: resolved per environment from config)"
        )
        diff_parser.add_argument(
            "--env", help="Environment to scope the search to (default: search all environments)"
        )
        # Like every command that works on a project: from outside it, name it.
        for sub in (list_parser, show_parser, verify_parser, diff_parser):
            UnifiedArgumentParser._add_discovery_args(sub)

    @staticmethod
    def _add_moved_subcommands(subparsers):
        """``ducta ai``, ``ducta ui`` and ``ducta server`` moved to ducta-ai (0.4.0): each
        takes any arguments and says where it went."""
        for name in ("ai", "ui", "server"):
            moved = subparsers.add_parser(
                name,
                add_help=False,
                help=f"Moved to ducta-ai: ducta-ai {name}",
                description=f"`ducta {name}` moved to ducta-ai: pip install ducta-ai, then "
                f"`ducta-ai {name if name != 'ai' else '<command>'}`.",
            )
            moved.set_defaults(moved_args=[])

    @staticmethod
    def _add_skill_subcommand(subparsers):
        from ducta.console.commands.skill_cmds import DEFAULT_TARGETS, TARGETS

        skill_parser = subparsers.add_parser(
            "skill",
            help="Install Ducta's skill for AI assistants (Claude Code, Codex, Gemini, Copilot…)",
            description=(
                "Ducta ships an agent skill in the open Agent Skills format (agentskills.io): "
                "instructions, references and checks that let an AI assistant install, "
                "configure, run and debug Ducta with you. Install it where your assistant "
                "looks for skills."
            ),
        )
        skill_sub = skill_parser.add_subparsers(
            dest="skill_command", help="Skill commands", required=True
        )
        install = skill_sub.add_parser(
            "install",
            help="Copy the skill into this project (or your home) for one or more assistants",
        )
        install.add_argument(
            "--target",
            action="append",
            choices=list(TARGETS),
            help=(
                "Assistant to install for; repeat for several. "
                + "; ".join(f"{k}: {t.label} ({t.project})" for k, t in TARGETS.items())
                + f". Default: {' and '.join(DEFAULT_TARGETS)}"
            ),
        )
        install.add_argument(
            "--global",
            dest="user",
            action="store_true",
            help="Install in your home directory, for every project, instead of this project",
        )
        install.add_argument("--path", help="Install into this skills folder instead")
        install.add_argument(
            "--force", action="store_true", help="Replace an installed skill of another version"
        )
        install.add_argument(
            "--agents-md",
            action="store_true",
            help="Also add a short Ducta section to the project's AGENTS.md, read by "
            "assistants without skill support",
        )
        export = skill_sub.add_parser(
            "export", help="Write the skill as a zip (for claude.ai, the Skills API, others)"
        )
        export.add_argument("--zip", default="ducta-skill.zip", help="Zip file to write")
        skill_sub.add_parser("path", help="Print where the packaged skill is")

    @staticmethod
    def _add_intent_subcommand(subparsers):
        intent_parser = subparsers.add_parser(
            "intent",
            help="Write an intent and see whether its code still answers it",
            description=(
                "An intent (intents/<name>.intent.yaml) says what one dataset must be: its "
                "inputs, columns, rules and examples. `ducta compile` turns it into code; "
                "these commands create one and compare each with its lock. No model is asked."
            ),
        )
        intent_sub = intent_parser.add_subparsers(
            dest="intent_command", help="Intent commands", required=True
        )
        new = intent_sub.add_parser("new", help="Create intents/<name>.intent.yaml to fill in")
        new.add_argument("name", help="The intent's name: it names the pipeline, node and function")
        new.add_argument(
            "--from",
            dest="sources",
            nargs="+",
            metavar="DATASET",
            help="Input datasets of the catalog (default: a placeholder)",
        )
        new.add_argument(
            "--produces", help="The catalog dataset it writes (default: a placeholder)"
        )
        UnifiedArgumentParser._add_discovery_args(new)

        status = intent_sub.add_parser(
            "status", help="Show each intent's state: in sync, intent changed, code edited..."
        )
        status.add_argument(
            "--deep",
            action="store_true",
            help="Also read the inputs' real schemas (starts Spark) to spot a changed source",
        )
        status.add_argument("--env", default="dev", help="Environment for --deep (default: dev)")
        UnifiedArgumentParser._add_output_format_arg(status, "Output format (default: rich)")
        UnifiedArgumentParser._add_discovery_args(status)

    @staticmethod
    def _add_compile_subcommand(subparsers):
        compile_parser = subparsers.add_parser(
            "compile",
            help="Prove an intent's code (--verify), or write its stub (--stub)",
            description=(
                "--stub writes the pipeline YAML and an empty function for an intent; you write "
                "the body. --verify proves the code on disk against the intent's examples, "
                "types and rules, without a model, and updates intents/<name>.lock.json. "
                "Having a model write the code is `ducta-ai compile <name>` (pip install "
                "ducta-ai)."
            ),
        )
        compile_parser.add_argument("name", help="The intent (intents/<name>.intent.yaml)")
        compile_parser.add_argument(
            "--verify",
            action="store_true",
            help="Prove the code on disk against the intent, with no model, and update the lock",
        )
        compile_parser.add_argument(
            "--stub",
            action="store_true",
            help="Write the pipeline YAML and an empty function, no model: you write the body, "
            "then run --verify (an existing function is kept; the YAML is refreshed)",
        )
        compile_parser.add_argument(
            "--env",
            default="dev",
            help="Environment whose data the sample is read from (default: dev)",
        )
        compile_parser.add_argument(
            "--sample-rows",
            type=int,
            default=5000,
            metavar="N",
            help="Rows of each real input the rules are checked on (default: 5000)",
        )
        compile_parser.add_argument(
            "--start-date",
            help="requires_dates intents: the window the sample is read with (default: the "
            "earliest start_date of the examples)",
        )
        compile_parser.add_argument(
            "--end-date",
            help="requires_dates intents: the window's end (default: the latest end_date "
            "of the examples)",
        )
        compile_parser.add_argument(
            "--no-lock",
            action="store_true",
            help="With --verify: report only, leave the lock as it is",
        )
        UnifiedArgumentParser._add_output_format_arg(
            compile_parser, "Output format (default: rich)"
        )
        UnifiedArgumentParser._add_discovery_args(compile_parser)
