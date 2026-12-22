#!/usr/bin/env python3
"""Check that every ``ducta`` command the documentation writes exists, flags included.

The docs, the module READMEs and the AI skill quote hundreds of commands
(``ducta config show --quality``, ``ducta start --sweep FILE``...). Written by hand,
they drift from the parser: a renamed flag or subcommand keeps being taught. This
walks the real ``UnifiedArgumentParser`` and reports every ``ducta ...`` written in a
code block or inline code whose subcommand or option does not exist. Tests run it, so
a stale mention fails CI.

Usage:
    python scripts/check_cli_docs.py           # list the problems; exit 1 if any
    python scripts/check_cli_docs.py --quiet   # only the count and the exit code
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

# Check this checkout's parser, never an installed (possibly older) ``ducta``.
ROOT = Path(__file__).resolve().parent.parent
_SRC = ROOT / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

#: Code-block languages whose lines are shell commands.
_SHELL = r"(?:bash|sh|shell|console)?"
#: A synopsis marks optional parts and alternatives: ``[--engine | --ml]``.
_SYNOPSIS = str.maketrans({"[": " ", "]": " ", "{": " ", "}": " "})


def documents(root: Path = ROOT) -> List[Path]:
    """Every file that teaches commands: docs, the root and module READMEs, the skill
    (but not its ``cli.md``, which is generated from the parser), and the package's
    Python: the READMEs the templates write into new projects, error messages and
    docstrings name commands too (a removed ``ducta stream stop`` lived on there)."""
    skill = root / "src" / "ducta" / "console" / "skills" / "ducta"
    return [
        root / "README.md",
        *sorted((root / "docs").rglob("*.rst")),
        *sorted((root / "src" / "ducta").glob("*/README.md")),
        *sorted(p for p in skill.rglob("*.md") if p.name != "cli.md"),
        *sorted((root / "src" / "ducta").rglob("*.py")),
    ]


#: Commands written wrong on purpose: the parser's "Did you mean" example.
IGNORED = frozenset({"ducta config valdiate"})


#: Where one shell command ends and the next ``ducta`` begins (``a | ducta b``).
_CHAINED = re.compile(r"\s*(?:\||&&|;)\s*(?=ducta\s)")


def _commands_in(line: str) -> List[str]:
    line = line.split("#", 1)[0].strip()
    found = re.search(r"(?:^|[;&|(]\s*|\$\s*)(ducta\s.*)$", line) or re.match(r"(ducta\s.*)", line)
    if not found:
        return []
    return [part for part in _CHAINED.split(found.group(1)) if part.startswith("ducta ")]


def commands(text: str, rst: bool = False) -> Iterator[str]:
    """``ducta …`` invocations in code blocks and in inline code."""
    blocks = re.findall(rf"```{_SHELL}\n(.*?)```", text, re.DOTALL)
    if rst:
        # `.. code-block:: bash` (or `::`) and its indented body.
        for match in re.finditer(
            rf"(?:\.\. code-block:: {_SHELL}|::)\n\n((?:[ \t]+.*\n|\n)+)", text
        ):
            blocks.append(match.group(1))
    for block in blocks:
        joined = re.sub(r"\\\n\s*", " ", block)
        for line in joined.splitlines():
            yield from _commands_in(line)
    for span in re.findall(r"``(ducta [^`]+)``" if rst else r"`(ducta [^`]+)`", text):
        yield from _commands_in(span)


def _subparsers(parser: argparse.ArgumentParser) -> Dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def _options(parser: argparse.ArgumentParser) -> set:
    return {o for a in parser._actions for o in a.option_strings}


def check(command: str, parser: Optional[argparse.ArgumentParser] = None) -> List[str]:
    """What in one ``ducta …`` command does not exist: a subcommand or an option."""
    from ducta.console.parser import UnifiedArgumentParser

    command = command.translate(_SYNOPSIS)
    try:
        tokens = shlex.split(command)[1:]  # quotes keep "$(date -d …)" one value
    except ValueError:
        tokens = command.split()[1:]
    tokens = [t.split("=", 1)[0] if t.startswith("--") else t for t in tokens if t != "|"]
    chain = [parser or UnifiedArgumentParser.create()]
    path = ["ducta"]
    problems: List[str] = []
    for token in tokens:
        subs = _subparsers(chain[-1])
        if not token.startswith("-") and token in subs and len(path) == len(chain):
            chain.append(subs[token])
            path.append(token)
            continue
        if re.match(r"--?[A-Za-z]", token):  # not `-` (stdin) nor a negative number
            flag = token.split("=", 1)[0]
            if not any(flag in _options(p) for p in chain):
                problems.append(f"`{command.strip()}`: {' '.join(path)} has no option {flag}")
        elif (
            len(path) == len(chain)
            and subs
            and not token.startswith(("<", "-"))
            and token.islower()
            and re.fullmatch(r"[a-z][a-z-]*", token)
        ):
            # A lower-case word where a subcommand is expected: one that does not exist.
            problems.append(f"`{command.strip()}`: {' '.join(path)} has no subcommand {token!r}")
        if not token.startswith("-"):
            path.append(token)  # anything else is a positional value: stop descending
    return problems


def problems(root: Path = ROOT) -> Tuple[int, List[str]]:
    """``(commands checked, problems)`` over every document, each problem located."""
    from ducta.console.parser import UnifiedArgumentParser

    parser = UnifiedArgumentParser.create()
    checked = 0
    found: List[str] = []
    for path in documents(root):
        text = path.read_text(encoding="utf-8")
        for command in commands(text, rst=path.suffix == ".rst"):
            if command.strip() in IGNORED:
                continue
            checked += 1
            found += [f"{path.relative_to(root)}: {p}" for p in check(command, parser)]
    return checked, sorted(set(found))


def main(argv: Optional[List[str]] = None) -> int:
    cli = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    cli.add_argument("--quiet", action="store_true", help="Only the count and exit code")
    args = cli.parse_args(argv)
    checked, found = problems()
    if found and not args.quiet:
        print("\n".join(found))
    print(f"{checked} commands checked, {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
