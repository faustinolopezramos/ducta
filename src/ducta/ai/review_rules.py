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

What a review finds without a model: the facts about a node, and the rules Ducta
is certain of (:func:`ducta_checks`).

Split out of :mod:`ducta.ai.review` (which still exports these names), so the
rules (read by the review, the pipeline review, Architect's build and the
intent agent) can be read and tested without the model's half.
"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from ducta.redaction import find_secrets, redact_code

SEVERITIES = ("high", "medium", "low")
AREAS = ("code", "config", "performance", "quality", "security")
#: The framework's per-node limit when nothing sets one (settings.node_timeout_seconds).
DEFAULT_NODE_TIMEOUT = 1800


@dataclass
class Finding:
    severity: str
    area: str
    title: str
    detail: str = ""
    suggestion: str = ""
    file: Optional[str] = None
    line: Optional[int] = None
    code: Optional[str] = None
    key: Optional[str] = None
    #: ``ducta`` (certain) or ``ai`` (the model's, checked against the code).
    source: str = "ducta"
    #: In a pipeline's review: the node it is about (``None``: the pipeline itself).
    node: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ReviewFacts:
    """What Ducta knows about the node before anyone reviews it."""

    pipeline: str
    pipeline_rel: str
    node: str
    env: str
    spec: Dict[str, Any]
    pipeline_settings: Dict[str, Any]
    settings: Dict[str, Any]
    #: Effective value and where it comes from, per node setting.
    effective: Dict[str, Tuple[Any, str]] = field(default_factory=dict)
    #: The function the node runs: file, first and last line, name, parameters.
    function: Optional[Dict[str, Any]] = None
    code_lines: List[str] = field(default_factory=list)
    #: Seconds per successful run, newest first.
    durations: List[float] = field(default_factory=list)
    #: How each output is written (``overwrite``, ``append``, ``merge``…).
    write_modes: Dict[str, str] = field(default_factory=dict)
    #: Nodes elsewhere that read this node's outputs.
    readers: Dict[str, List[str]] = field(default_factory=dict)
    problems: List[Dict[str, Any]] = field(default_factory=list)

    def numbered_code(self, remote: bool) -> str:
        if not self.function:
            return ""
        start = self.function["line"]
        shown = "\n".join(f"{start + i:>4}  {text}" for i, text in enumerate(self.code_lines))
        return redact_code(shown) if remote and find_secrets(shown) else shown

    def line_text(self, line: int) -> Optional[str]:
        if not self.function:
            return None
        i = line - self.function["line"]
        return self.code_lines[i] if 0 <= i < len(self.code_lines) else None


# ── what Ducta can tell for certain ─────────────────────────────────────────

_PULLS = {"collect", "toPandas", "toLocalIterator"}
_ROW_BY_ROW = {"iterrows", "itertuples"}
#: ``save`` is not here: the name is too common (a model, a figure), and
#: Spark's ``df.write…save()`` is caught by its ``.write``.
_WRITES = {
    "to_csv",
    "to_parquet",
    "to_json",
    "to_excel",
    "saveAsTable",
    "insertInto",
    "to_sql",
    "to_pickle",
    "to_feather",
    "to_hdf",
    "to_orc",
    "to_stata",
    "to_xml",
    "to_gbq",
}
_READS = {
    "read_csv",
    "read_parquet",
    "read_json",
    "read_excel",
    "read_sql",
    "read_table",
    "read_sql_query",
    "read_sql_table",
    "read_pickle",
    "read_feather",
    "read_orc",
    "read_hdf",
    "read_xml",
    "read_html",
    "read_gbq",
    "read_fwf",
    "read_stata",
}
#: What the session of a Spark function is usually called (``spark.read``, ``self.spark.read``).
_SPARK_NAMES = {"spark", "sparkSession", "session"}
#: pandas' ``to_*`` writers return the text when given no path: serialising in memory.
_PATH_KEYWORDS = {
    "path",
    "path_or_buf",
    "path_or_buffer",
    "buf",
    "excel_writer",
    "fname",
    "file",
    "con",  # to_sql
    "destination_table",  # to_gbq
}
#: What a node's function has no business doing: running commands, reaching the
#: network, deleting files, evaluating text as code. Not a sandbox — a net that
#: catches the obvious, so the person reading the diff is told where to look.
_RISKY_MODULES = {
    "subprocess": "runs commands",
    "socket": "opens network connections",
    "requests": "calls the network",
    "httpx": "calls the network",
    "urllib.request": "calls the network",
    "urllib3": "calls the network",
    "http.client": "calls the network",
    "ftplib": "calls the network",
    "smtplib": "sends mail",
    "ctypes": "loads native code",
}
_RISKY_CALLS = {
    "os.system": "runs commands",
    "os.popen": "runs commands",
    "os.remove": "deletes files",
    "os.unlink": "deletes files",
    "os.rmdir": "deletes files",
    "shutil.rmtree": "deletes files",
    "eval": "runs text as code",
    "exec": "runs text as code",
    "compile": "runs text as code",
    "__import__": "imports by name",
    "importlib.import_module": "imports by name",
    "os.rename": "moves files",
    "os.replace": "moves files",
    "os.removedirs": "deletes files",
    "os.makedirs": "creates folders",
    "shutil.move": "moves files",
    "shutil.copy": "copies files",
    "shutil.copy2": "copies files",
    "shutil.copyfile": "copies files",
    "shutil.copytree": "copies files",
    "os.execv": "runs commands",
    "os.execve": "runs commands",
    "os.execvp": "runs commands",
    "os.execl": "runs commands",
    "os.spawnl": "runs commands",
    "os.spawnv": "runs commands",
    "pickle.load": "loads objects that run code",
    "pickle.loads": "loads objects that run code",
    "marshal.loads": "loads objects that run code",
    "cloudpickle.loads": "loads objects that run code",
}
#: ``Path(...).write_text()`` and friends, whatever the object is called.
_RISKY_METHODS = {"write_text", "write_bytes", "unlink", "rmdir"}
_SQL_CHANGES = ("drop", "delete", "insert", "truncate", "create", "alter", "merge", "update")


def _dotted(node: ast.AST) -> str:
    """``a.b.c`` for a name or an attribute chain, else ``""``."""
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _aliases(tree: ast.AST) -> Dict[str, str]:
    """Name → what it imports: ``import os as o`` gives ``o → os``; ``from os import system``
    gives ``system → os.system``."""
    out: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    out[a.asname] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                out[a.asname or a.name] = f"{node.module}.{a.name}"
    return out


def _resolved(node: ast.AST, aliases: Dict[str, str]) -> str:
    """:func:`_dotted` with its first name replaced by what it was imported as."""
    dotted = _dotted(node)
    head, _, rest = dotted.partition(".")
    if head in aliases:
        return aliases[head] + ("." + rest if rest else "")
    return dotted


def _risk(item: ast.AST, aliases: Optional[Dict[str, str]] = None) -> Optional[Tuple[str, str]]:
    """``(what, why)`` when *item* (an import or a call) is something a node should not do."""
    aliases = aliases or {}
    if isinstance(item, ast.Import):
        names = [a.name for a in item.names]
    elif isinstance(item, ast.ImportFrom):
        names = [item.module or ""]
    elif isinstance(item, ast.Call):
        dotted = _resolved(item.func, aliases)
        if dotted in _RISKY_CALLS:
            return dotted, _RISKY_CALLS[dotted]
        if isinstance(item.func, ast.Attribute) and item.func.attr in _RISKY_METHODS:
            return item.func.attr, "writes or deletes files"
        if dotted.endswith("spark.sql") and item.args:
            first = item.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                if first.value.lstrip().lower().startswith(_SQL_CHANGES):
                    return "spark.sql", "changes tables"
        return None
    else:
        return None
    for name in names:
        for module, why in _RISKY_MODULES.items():
            if name == module or name.startswith(module + "."):
                return module, why
    return None


def _in_memory(name: str, call: ast.Call) -> bool:
    """``df.to_json()`` with no path returns the text: nothing is written."""
    return (
        name.startswith("to_")
        and not call.args
        and not any(k.arg in _PATH_KEYWORDS for k in call.keywords)
    )


def code_findings(facts: ReviewFacts) -> List[Finding]:
    if not facts.function:
        return []
    start = facts.function["line"]
    try:
        tree = ast.parse("\n".join(facts.code_lines))
    except SyntaxError:
        return []
    out: List[Finding] = []
    seen: Set[Tuple[str, int]] = set()
    aliases = _aliases(tree)

    def add(kind: str, node: ast.AST, finding: Finding) -> None:
        line = start + getattr(node, "lineno", 1) - 1
        if (kind, line) in seen:
            return
        seen.add((kind, line))
        finding.file, finding.line = facts.function["file"], line  # type: ignore[index]
        finding.code = (facts.line_text(line) or "").strip() or None
        out.append(finding)

    for item in ast.walk(tree):
        risky = _risk(item, aliases)
        if risky:
            what, why = risky
            add(
                "risk",
                item,
                Finding(
                    "high",
                    "security",
                    f"The code {why} (`{what}`)",
                    "A node's function transforms the DataFrames it receives; this reaches "
                    "outside them, and it runs with the same access as the pipeline.",
                    "Remove it, or move it out of the node (an ingest node, a source, a job of "
                    "its own). If it is intended, say so in the review.",
                ),
            )
        if not isinstance(item, ast.Call):
            continue
        name = (
            item.func.attr
            if isinstance(item.func, ast.Attribute)
            else item.func.id
            if isinstance(item.func, ast.Name)
            else ""
        )
        if isinstance(item.func, ast.Name) and name != "open":
            # ``from pandas import read_sql_query as q``: judged by what it is, not what it is called.
            name = aliases.get(name, name).rsplit(".", 1)[-1]
        if (
            isinstance(item.func, ast.Attribute)
            and item.func.attr == "table"
            and _resolved(item.func.value, aliases).split(".")[-1] in _SPARK_NAMES
        ):
            add(
                "io",
                item,
                Finding(
                    "medium",
                    "code",
                    "The function reads a table itself (`spark.table`)",
                    "Inputs read inside the function are invisible to Ducta: no lineage, no "
                    "fingerprint in the certificate, the same table in every environment.",
                    "Declare it in the catalog and take it as an input.",
                ),
            )
        if name in _PULLS:
            add(
                "pull",
                item,
                Finding(
                    "medium",
                    "performance",
                    f"`{name}()` brings every row to one machine",
                    "It loads the whole dataset into the driver's memory: fine on a sample, a crash on real volumes.",
                    "Keep the work in the DataFrame API (aggregate, join, filter) and return the DataFrame.",
                ),
            )
        elif name in _ROW_BY_ROW:
            add(
                "rows",
                item,
                Finding(
                    "medium",
                    "performance",
                    f"`{name}()` processes the data row by row",
                    "Python loops over rows are orders of magnitude slower than column operations.",
                    "Use vectorised column expressions instead.",
                ),
            )
        elif (
            (name in _WRITES and not _in_memory(name, item))
            or (name == "open" and isinstance(item.func, ast.Name))
            or name in _READS
        ):
            verb = "writes" if name in _WRITES else "reads"
            add(
                "io",
                item,
                Finding(
                    "medium",
                    "code",
                    f"The function {verb} files itself (`{name}`)",
                    "Ducta reads a node's inputs and writes its outputs from the catalog; I/O inside the "
                    "function escapes environments, lineage and the run certificate.",
                    "Declare the dataset in the catalog, take it as an input and return the result.",
                ),
            )
    # ``df.write.parquet(…)`` chains on ``.write``; ``f.write(text)`` calls it:
    # only the first is a DataFrame written by the function itself.
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for item in ast.walk(tree):
        if (
            isinstance(item, ast.Attribute)
            and item.attr in ("write", "writeStream")
            and isinstance(item.value, (ast.Name, ast.Attribute, ast.Call))
            and id(item) not in called
        ):
            add(
                "io",
                item,
                Finding(
                    "medium",
                    "code",
                    "The function writes a DataFrame itself (`.write`)",
                    "Ducta writes a node's outputs from the catalog; a write inside the function escapes "
                    "environments, lineage and the run certificate.",
                    "Return the DataFrame and let the node's output write it.",
                ),
            )
        if (
            isinstance(item, ast.Attribute)
            and item.attr in ("read", "readStream")
            and _resolved(item.value, aliases).split(".")[-1] in _SPARK_NAMES
        ):
            add(
                "io",
                item,
                Finding(
                    "medium",
                    "code",
                    "The function reads data itself (`spark.read`)",
                    "Inputs read inside the function are invisible to Ducta: no lineage, no fingerprint "
                    "in the certificate, the same path in every environment.",
                    "Declare it in the catalog and take it as an input.",
                ),
            )
    secrets = find_secrets("\n".join(facts.code_lines))
    if secrets:
        out.append(
            Finding(
                "high",
                "security",
                f"A credential is written in the code ({secrets[0]})",
                "Anyone who can read the repository can use it, and it travels with every copy.",
                "Read it from an environment variable or the source configuration instead.",
                file=facts.function["file"],
            )
        )
    return out


def _config_findings(facts: ReviewFacts) -> List[Finding]:
    out: List[Finding] = []
    retry = facts.effective.get("retry", (facts.spec.get("retry"), ""))[0] or 0
    appending = [ds for ds, mode in facts.write_modes.items() if mode == "append"]
    if retry and appending:
        out.append(
            Finding(
                "high",
                "config",
                "A retried node appends: a retry can duplicate rows",
                f"retry is {retry} and {', '.join(appending)} is written with mode append; an attempt "
                "that fails after writing part of it is written again.",
                "Write with mode merge (with keys) or overwrite a partition, or set retry: 0.",
                key="retry",
            )
        )
    timeout = facts.effective.get("timeout_seconds", (facts.spec.get("timeout_seconds"), ""))[0]
    limit = timeout or facts.settings.get("node_timeout_seconds") or DEFAULT_NODE_TIMEOUT
    if facts.durations and max(facts.durations) > 0.8 * float(limit):
        out.append(
            Finding(
                "medium",
                "config",
                "Runs come close to the node's timeout",
                f"The slowest of the last {len(facts.durations)} runs took {max(facts.durations):.0f} s "
                f"of a {float(limit):.0f} s limit; a little more data and it fails.",
                "Raise timeout_seconds for this node, or make it faster.",
                key="timeout_seconds",
            )
        )
    fn = facts.function or {}
    params = set(fn.get("params") or [])
    dates = {"start_date", "end_date"}
    requires = bool(facts.pipeline_settings.get("requires_dates"))
    if fn and requires and not (dates <= params or fn.get("varkw")):
        out.append(
            Finding(
                "medium",
                "config",
                "The pipeline requires dates the function cannot receive",
                f"requires_dates is true, but {fn.get('function')}() has no start_date/end_date "
                "parameters: the dates of a run never reach it.",
                "Add start_date and end_date parameters, or set requires_dates: false.",
                file=fn.get("file"),
                line=fn.get("line"),
                key="requires_dates",
            )
        )
    read_elsewhere = [ds for ds in facts.readers if facts.readers[ds]]
    if read_elsewhere and not facts.spec.get("quality"):
        users = sorted({u for ds in read_elsewhere for u in facts.readers[ds]})
        out.append(
            Finding(
                "low",
                "quality",
                "Other nodes read this output, and nothing checks it",
                f"{', '.join(users[:5])} read {', '.join(read_elsewhere)}; bad data here reaches them silently.",
                "Add a quality block (or `ducta ai quality " f"{facts.pipeline} {facts.node}`).",
                key="quality",
            )
        )
    for p in facts.problems:
        out.append(
            Finding(
                "high" if p.get("severity") == "error" else "low",
                "config",
                "The validator reports a problem",
                str(p.get("message") or ""),
                str(
                    ((p.get("fix") or {}).get("label")) or "Run `ducta config validate` and fix it."
                ),
                file=p.get("file"),
                line=p.get("line"),
            )
        )
    return out


def ducta_checks(facts: ReviewFacts) -> List[Finding]:
    """The findings Ducta is certain of, without a model."""
    order = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(code_findings(facts) + _config_findings(facts), key=lambda f: order[f.severity])


# ── the code a draft adds ───────────────────────────────────────────────────


def _statements(source: str) -> Optional[List[str]]:
    try:
        return [ast.dump(node) for node in ast.parse(source).body]
    except SyntaxError:
        return None


def new_code_problems(root: Path, files: Dict[str, str]) -> List[str]:
    """What Ducta's review flags (I/O, ``collect()``, credentials) in the code the draft adds."""
    out: List[str] = []
    for rel, text in files.items():
        if not rel.endswith(".py"):
            continue
        path = Path(root) / rel
        old_source = path.read_text(encoding="utf-8") if path.is_file() else ""
        before = set(_statements(old_source) or [])
        # A line the file already had is not the draft's: a fix that touches a function
        # which reads a file does not have to take that read out.
        old_lines = {line.strip() for line in old_source.splitlines()}
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue  # the validator says so
        lines = text.splitlines()
        for node in tree.body:
            if ast.dump(node) in before:
                continue  # was there already
            first = node.lineno
            last = getattr(node, "end_lineno", None) or first
            facts = ReviewFacts("", "", "", "dev", {}, {}, {})
            facts.function = {"file": rel, "line": first, "function": ""}
            facts.code_lines = lines[first - 1 : last]
            out += [
                f"{rel}:{f.line or first}: {f.title} — {f.suggestion}"
                for f in code_findings(facts)
                if not (f.code and f.code in old_lines)
            ]
    return out
