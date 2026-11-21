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

A review of one node: its code and how it is set to run.

Two passes, and Ducta has the last word on both:

* :func:`ducta_checks` — what Ducta can tell for certain, without a model: a
  retried node that appends (duplicate rows), runs close to their timeout,
  I/O or ``collect()`` inside the node's function, a credential in the code,
  dates the function cannot receive, an output others read with no checks.
* :func:`review_node` — those findings, plus the model's, from the node's code
  (numbered), its effective settings in the environment, how long its last
  runs took and what the validator says. A finding of the model's must point
  at something real: a line of the node's function (and quote it), or a
  setting the node has. One that does not is dropped and counted.

A review changes nothing. Each finding says what to do; turning one into a
change is a fix draft (``ducta ai fix PIPELINE --note …``), reviewed like any other.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Type, TypeVar

import yaml  # type: ignore[import-untyped]

from ducta import state
from ducta.ai.builder import find_pipeline_file
from ducta.ai.config import output_limit_hint
from ducta.ai.context import node_function
from ducta.ai.errors import AINotFoundError
from ducta.ai.loop import ask, check_fits, parse_answer, prompt_version, validate_files
from ducta.ai.policy import require_allowed
from ducta.ai.providers import LLMProvider
from ducta.ai.review_rules import (
    AREAS,
    SEVERITIES,
    Finding,
    ReviewFacts,
    ducta_checks,
)
from ducta.ai.store import now, read_json, safe_name, write_json
from ducta.redaction import redact_config

#: The most findings of the model's that are kept.
MAX_AI_FINDINGS = 8
#: The most lines of the node's function sent.
MAX_FUNCTION_LINES = 200
#: Runs looked at for durations.
RECENT_RUNS = 10

REVIEW_PROMPT = """\
You review one node of a Ducta data pipeline: its Python function and how it \
is set to run. Ducta gives you the facts and the findings it is sure of; add \
what it cannot see — logic errors, wrong assumptions about the data, wasteful \
Spark or pandas, settings that do not fit what the runs show.

Answer with ONE fenced block, ```yaml review, then nothing else:
```yaml review
findings:
  - severity: high | medium | low
    area: code | config | performance | quality | security
    title: <what is wrong, in at most 10 words>
    line: <line number of the node's function, when it is about code>
    code: <the exact text of that line, or the part of it that matters>
    key: <the setting it is about, e.g. retry, timeout_seconds, settings.shuffle_partitions>
    detail: <why it matters here, one or two sentences>
    suggestion: <the smallest change that fixes it>
```
Rules:
- At most {max} findings, the most important first. None is a fine answer: \
`findings: []`.
- A finding about code gives `line` and `code` copied from the numbered code \
exactly; Ducta drops one whose line or text does not match.
- Do not repeat what Ducta already found. Do not invent columns, files or \
settings. Prefer facts from the runs over guesses.
- Write title, detail and suggestion in the language of the user's note, or \
English.
"""


R = TypeVar("R", bound="FindingsRecord")


class FindingsRecord:
    """What a node's and a pipeline's review share: findings, kept as JSON."""

    findings: List[Finding]

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = asdict(self)  # type: ignore[call-overload]
        out["findings"] = [f.to_dict() for f in self.findings]
        return out

    @classmethod
    def from_dict(cls: Type[R], data: Dict[str, Any]) -> R:
        data = dict(data)
        fields = set(Finding.__dataclass_fields__)
        data["findings"] = [
            Finding(**{k: v for k, v in f.items() if k in fields})
            for f in data.get("findings") or []
        ]
        known = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})

    @classmethod
    def read(cls: Type[R], path: Path) -> Optional[R]:
        """The record kept at *path*, or ``None`` when it is missing or unreadable."""
        data = read_json(path)
        if not isinstance(data, dict):
            return None
        try:
            return cls.from_dict(data)
        except (ValueError, TypeError, AttributeError):
            return None


def merge_findings(found: List[Finding], checked: List[Finding], limit: int) -> List[Finding]:
    """Ducta's *found*, plus up to *limit* of the model's *checked* that say something new.

    What Ducta already said (the same setting, or the same line, of the same node)
    is not said twice. Ordered by :func:`order_findings`.
    """
    said = {(f.node, f.key) for f in found if f.key} | {(f.node, f.line) for f in found if f.line}
    kept = [
        f
        for f in checked
        if (f.node, f.key) not in said and ((f.node, f.line) not in said or f.key)
    ]
    return order_findings(found + kept[:limit])


def order_findings(findings: List[Finding]) -> List[Finding]:
    """By severity, Ducta's first, then by node."""
    rank = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(findings, key=lambda f: (rank[f.severity], f.source != "ducta", f.node or ""))


def unread_note(truncated: bool) -> str:
    """Why only Ducta's findings are shown: the model's answer was cut off, or unreadable."""
    if truncated:
        return (
            "The model's answer was cut off by its output limit; only Ducta's findings are "
            f"shown ({output_limit_hint()})."
        )
    return "The model's answer could not be read; only Ducta's findings are shown."


@dataclass
class Review(FindingsRecord):
    pipeline: str
    node: str
    env: str
    created_at: str
    findings: List[Finding]
    #: The model that added findings; ``None`` when only Ducta's checks ran.
    model: Optional[str] = None
    #: Findings of the model's dropped: they pointed at nothing real.
    dropped: int = 0
    notes: str = ""
    usage: Dict[str, int] = field(default_factory=dict)
    #: Which version of the prompt made it (:func:`ducta.ai.loop.prompt_version`).
    prompt_version: str = ""


# ── facts ───────────────────────────────────────────────────────────────────


def _function_info(root: Path, node: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    where = node_function(root, node)
    if not where:
        return None, []
    lines = (root / where["file"]).read_text(encoding="utf-8").splitlines()
    end = min(where["end"], where["line"] + MAX_FUNCTION_LINES - 1, len(lines))
    code = lines[where["line"] - 1 : end]
    try:
        fn = next(
            n
            for n in ast.parse("\n".join(lines)).body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name == where["function"]
        )
        args = fn.args
        where["params"] = [a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]]
        where["varkw"] = args.kwarg is not None
    except (StopIteration, SyntaxError):
        where["params"], where["varkw"] = [], False
    where["end"] = end
    return where, code


def _durations(root: Path, env: str, pipeline: str, node: str) -> List[float]:
    from ducta.runs.certificates import certificates

    runs: List[Tuple[str, float]] = []
    for _env, cert in certificates(root, env):
        if cert.get("pipeline") != pipeline:
            continue
        for n in cert.get("nodes") or []:
            if n.get("name") == node and n.get("status") == "success" and n.get("duration_seconds"):
                runs.append((str(cert.get("started_at") or ""), float(n["duration_seconds"])))
    return [d for _, d in sorted(runs, reverse=True)[:RECENT_RUNS]]


def review_facts(
    root: Path,
    pipeline: str,
    node: str,
    env: str = "dev",
    *,
    resolved: Optional[Dict[str, Any]] = None,
    problems: Optional[List[Dict[str, Any]]] = None,
) -> ReviewFacts:
    """The node as it runs in *env*: settings, code, recent durations, problems.

    *resolved* (the project in *env*) and *problems* (the validator's) can be
    passed in when several nodes are looked at: they are the project's, not the node's.
    """
    from ducta.setting.node_effective_config import effective_node_config
    from ducta.setting.project.loader import apply_environment, read_project

    root = Path(root).resolve()
    path = find_pipeline_file(root, pipeline)
    if resolved is None:
        resolved = apply_environment(read_project(root), env)
    pdoc = (resolved.get("pipelines") or {}).get(pipeline) or yaml.safe_load(
        path.read_text(encoding="utf-8")
    )
    nodes = (pdoc or {}).get("nodes") or {}
    if node not in nodes:
        raise AINotFoundError(
            f"No node '{node}' in pipeline '{pipeline}' (its nodes: {', '.join(nodes) or 'none'})"
        )
    facts = ReviewFacts(
        pipeline=pipeline,
        pipeline_rel=path.relative_to(root).as_posix(),
        node=node,
        env=env,
        spec=dict(nodes[node] or {}),
        pipeline_settings={k: v for k, v in (pdoc or {}).items() if k != "nodes"},
        settings=dict(resolved.get("settings") or {}),
    )
    try:
        table = effective_node_config(root, pipeline, node)
        column = env if env in table.get("environments", []) else "base"
        facts.effective = {
            row["key"]: (row["values"].get(column), row["sources"].get(column, ""))
            for row in table.get("rows", [])
        }
    except Exception:  # noqa: BLE001 — the node's own keys still say most
        facts.effective = {}
    facts.function, facts.code_lines = _function_info(root, node)
    facts.durations = _durations(root, env, pipeline, node)
    catalog = resolved.get("catalog") or {}
    for out in facts.spec.get("outputs") or []:
        found = catalog.get(out)
        entry: Dict[str, Any] = found if isinstance(found, dict) else {}
        raw_write = entry.get("write")
        write: Dict[str, Any] = raw_write if isinstance(raw_write, dict) else {}
        facts.write_modes[str(out)] = str(write.get("mode") or "overwrite")
    for pname, p in (resolved.get("pipelines") or {}).items():
        for nname, nspec in ((p or {}).get("nodes") or {}).items():
            ins = (nspec or {}).get("inputs") or {}
            values = ins.values() if isinstance(ins, dict) else ins
            for ds in values:
                if str(ds) in facts.write_modes and not (pname == pipeline and nname == node):
                    facts.readers.setdefault(str(ds), []).append(f"{pname}.{nname}")
    files = {facts.pipeline_rel, (facts.function or {}).get("file")}
    facts.problems = [
        p
        for p in (problems if problems is not None else validate_files(root, {}))
        if p.get("severity") in ("error", "warning")
        and (
            p.get("node") == node
            or (p.get("file") in files and p.get("pipeline") in (None, pipeline))
        )
    ]
    return facts


# ── the model's findings, checked ───────────────────────────────────────────


def _known_keys() -> Set[str]:
    from ducta.setting.project.schema import PipelineFile, TransformNode

    return set(TransformNode.model_fields) | set(PipelineFile.model_fields) | {"description"}


_SETTINGS_KEYS = {
    "spark_config",
    "shuffle_partitions",
    "max_parallel_nodes",
    "node_timeout_seconds",
    "execution_timeout_seconds",
    "run_lock",
    "mode",
    "evidence_level",
    "fail_on_error",
}


def check_finding(raw: Any, facts: ReviewFacts) -> Optional[Finding]:
    """The model's finding if it points at something real, else ``None``."""
    if not isinstance(raw, dict):
        return None
    severity = str(raw.get("severity") or "").lower().strip()
    area = str(raw.get("area") or "").lower().strip()
    title = str(raw.get("title") or "").strip()
    if severity not in SEVERITIES or area not in AREAS or not title:
        return None
    finding = Finding(
        severity,
        area,
        title,
        detail=str(raw.get("detail") or "").strip(),
        suggestion=str(raw.get("suggestion") or "").strip(),
        source="ai",
    )
    line, code, key = raw.get("line"), raw.get("code"), raw.get("key")
    if line is not None:
        try:
            line = int(line)
        except (TypeError, ValueError):
            return None
        text = facts.line_text(line)
        if text is None:
            return None  # not a line of the node's function
        if code:
            wanted = re.sub(r"\s+", " ", str(code)).strip().strip("`")
            if wanted and wanted not in re.sub(r"\s+", " ", text):
                return None  # quotes text that is not on that line
        finding.file, finding.line, finding.code = facts.function["file"], line, text.strip()  # type: ignore[index]
    if key:
        key = str(key).strip()
        head, _, rest = key.partition(".")
        if head == "settings":
            if rest.split(".")[0] not in _SETTINGS_KEYS | set(facts.settings):
                return None
        elif head not in _known_keys():
            return None
        finding.key = key
    if line is None and not key and area in ("code", "security"):
        return None  # code findings must say where
    return finding


def _render(facts: ReviewFacts, found: List[Finding], remote: bool, note: str) -> str:
    # Settings and the node's spec may hold credentials written inline (an
    # ingest's options, a storage key in spark_config): the model gets ***.
    settings = redact_config(
        {k: v for k, v in facts.settings.items() if k in _SETTINGS_KEYS and v not in (None, {}, [])}
    )
    node = redact_config({k: v for k, v in facts.spec.items() if k not in ("description",)})
    facts_doc: Dict[str, Any] = {
        "pipeline": facts.pipeline,
        "node": facts.node,
        "environment": facts.env,
        "requires_dates": bool(facts.pipeline_settings.get("requires_dates")),
        "outputs written with": facts.write_modes,
        "read elsewhere by": facts.readers,
        "seconds per recent run (newest first)": facts.durations or "no successful run yet",
    }
    effective = {
        k: f"{redact_config({k: v})[k]} ({src})"
        for k, (v, src) in facts.effective.items()
        if v is not None
    }
    parts = [
        "# The node\n```json\n" + json.dumps(facts_doc, indent=2, default=str) + "\n```",
        "# Its configuration\n```yaml\n" + yaml.safe_dump(node, sort_keys=False).strip() + "\n```",
    ]
    if effective:
        parts.append(
            "# Effective settings (value and where it comes from)\n"
            + json.dumps(effective, indent=2, default=str)
        )
    if settings:
        parts.append(
            "# Project settings in this environment\n" + json.dumps(settings, indent=2, default=str)
        )
    code = facts.numbered_code(remote)
    if code:
        f = facts.function or {}
        parts.append(
            f"# The function it runs: {f.get('function')} in {f.get('file')}\n```python\n{code}\n```"
        )
    if found:
        parts.append(
            "# Ducta already found (do not repeat)\n"
            + "\n".join(
                f"- [{x.severity}] {x.title}" + (f" (line {x.line})" if x.line else "")
                for x in found
            )
        )
    if note.strip():
        parts.append("# What the user says\n" + note.strip())
    return "\n\n".join(parts)


#: What a review's answer holds at its top level.
_REVIEW_KEYS = ("findings", "ideas")
_TOP_KEY = re.compile(r"^(findings|ideas)\s*:\s*(\[\s*\])?\s*$")
_ITEM = re.compile(r"^(\s*)-\s")


#: A numbered code line pasted under ``code:`` (`` 91      cleaned = …``).
_NUMBERED = re.compile(r"^\s{0,3}\d{1,6}(?:\s{2,}\S.*)?\s*$")
_TEXT_FIELD = re.compile(r"^(\s+(?:-\s+)?(?:code|title|detail|suggestion)\s*:\s+)(\S.*?)\s*$")


def _repair(body: str) -> str:
    """A review block as a small model often breaks it, mended: the numbered code lines
    it pastes after ``code:`` dropped (Ducta checks that one line against the source
    anyway), and free-text values quoted (``code: if x:  # Spark`` is not YAML)."""
    out: List[str] = []
    for line in body.splitlines():
        if _NUMBERED.match(line):
            continue
        m = _TEXT_FIELD.match(line)
        if m and m.group(2)[0] not in "'\"|>[{":
            line = m.group(1) + "'" + m.group(2).replace("'", "''") + "'"
        out.append(line)
    return "\n".join(out)


def _salvage(body: str) -> Optional[Dict[str, Any]]:
    """A review block that does not parse: mended (:func:`_repair`), then each item
    read on its own, so one broken finding no longer makes the whole answer unreadable.
    """
    body = _repair(body)
    try:
        whole = yaml.safe_load(body)
    except yaml.YAMLError:
        whole = None
    if isinstance(whole, dict):
        return whole
    sections: Dict[str, List[str]] = {}
    current: Optional[List[str]] = None
    for line in body.splitlines():
        top = _TOP_KEY.match(line)
        if top:
            current = sections.setdefault(top.group(1), [])
        elif current is not None:
            current.append(line)
    if not sections:
        return None
    out: Dict[str, Any] = {}
    for key, lines in sections.items():
        indents = [len(m.group(1)) for m in map(_ITEM.match, lines) if m]
        items: List[Any] = []
        if indents:
            indent = min(indents)
            chunk: List[str] = []
            for line in lines + [" " * indent + "- "]:  # a sentinel closes the last item
                m = _ITEM.match(line)
                if m and len(m.group(1)) == indent and chunk:
                    try:
                        loaded = yaml.safe_load("\n".join(chunk))
                    except yaml.YAMLError:
                        loaded = None  # the broken item: dropped, the others kept
                    if isinstance(loaded, list):
                        items += [x for x in loaded if x is not None]
                    chunk = []
                chunk.append(line)
        out[key] = items
    return out


def answer_mapping(text: str) -> Dict[str, Any]:
    """The YAML (or JSON) mapping a review answer holds, or ``{}``.

    The first block holding ``findings`` or ``ideas`` wins: a model often quotes
    a node's YAML or the facts' JSON before its review. Failing that, the first
    block that is a mapping; with no block at all, the whole answer when it holds
    one of those keys.
    """
    answer = parse_answer(text)
    bodies = [b for lang, b in answer.unnamed if lang in ("yaml", "yml", "json", "")] + list(
        answer.files.values()
    )
    if not bodies and not answer.catalog:
        # No block: the whole answer, only when it is plainly a review (prose that
        # happens to parse as a mapping is not one).
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            data = None
        return data if isinstance(data, dict) and any(k in data for k in _REVIEW_KEYS) else {}
    mappings: List[Dict[str, Any]] = []
    for body in bodies:
        try:
            data = yaml.safe_load(body)
        except yaml.YAMLError:
            data = _salvage(body)
        if isinstance(data, dict):
            if any(k in data for k in _REVIEW_KEYS):
                return data
            mappings.append(data)
    return mappings[0] if mappings else {}


def review_node(
    root: Path,
    pipeline: str,
    node: str,
    provider: Optional[LLMProvider],
    *,
    env: str = "dev",
    note: str = "",
) -> Review:
    """Ducta's findings, plus the model's when *provider* is given — each checked."""
    root = Path(root).resolve()
    facts = review_facts(root, pipeline, node, env)
    found = ducta_checks(facts)
    review = Review(
        pipeline=pipeline,
        node=node,
        env=env,
        created_at=now(),
        findings=list(found),
    )
    if provider is None:
        return review
    require_allowed(root, provider.config)
    message = _render(facts, found, remote=not provider.config.is_local, note=note)
    system = REVIEW_PROMPT.format(max=MAX_AI_FINDINGS)
    check_fits(provider.config, system, message)
    completion, review.usage = ask(
        provider,
        system,
        message,
        readable=lambda text: isinstance(answer_mapping(text).get("findings"), list),
        again="Answer again with ONLY the ```yaml block holding `findings:`.",
    )
    review.model = completion.model or provider.config.model
    review.prompt_version = prompt_version(system)
    raw = answer_mapping(completion.text).get("findings")
    if not isinstance(raw, list):
        review.notes = unread_note(completion.truncated)
        return review
    asked = raw[: MAX_AI_FINDINGS * 2]
    checked = [f for f in (check_finding(r, facts) for r in asked) if f]
    review.dropped = len(asked) - len(checked)
    review.findings = merge_findings(found, checked, MAX_AI_FINDINGS)
    return review


# ── kept per node ───────────────────────────────────────────────────────────


def _path(root: Path, pipeline: str, node: str) -> Path:
    return state.ai_dir(root, "reviews", f"{safe_name(pipeline)}__{safe_name(node)}.json")


def save_review(root: Path, review: Review) -> Path:
    return write_json(_path(root, review.pipeline, review.node), review.to_dict())


def load_review(root: Path, pipeline: str, node: str) -> Optional[Review]:
    return Review.read(_path(root, pipeline, node))
