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

Project configuration, format 2 — the single source of truth for its shape.

A project is three kinds of file::

    ducta.yaml            version: 2, project, paths, settings, environments
    catalog.yaml          every dataset, once — inputs and outputs alike
    pipelines/*.yaml      one pipeline per file, with its nodes

Unknown keys are errors, not warnings: a misspelled key that was kept "as-is"
and ignored is how a typo silently changes behaviour. Free-form data goes
under ``metadata``.

The engine does not read these models. ``ducta.setting.project.loader``
compiles them to the five configuration documents the engine has always
consumed, so a project behaves identically in either format.
"""

from __future__ import annotations

import difflib
import re
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROJECT_FORMAT_VERSION = 2


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# ── ducta.yaml ───────────────────────────────────────────────────────────────


#: ``metadata`` keys the UI reads (ADR 0001). Checked when present; others pass as-is.
_SLA = re.compile(
    r"^(?:(?:hourly|daily|weekly|monthly)(?: \d{1,2}:\d{2})?|\d+[smhd])$", re.IGNORECASE
)


def check_metadata(value: Dict[str, Any]) -> Dict[str, Any]:
    """Type-check the recognised ``metadata`` keys; free-form keys pass unchanged."""
    if not isinstance(value, dict):
        raise ValueError("metadata must be a mapping")
    owner = value.get("owner")
    if owner is not None and not (isinstance(owner, str) and owner.strip()):
        raise ValueError("metadata.owner must be a non-empty string")
    for key in ("tags", "pii"):
        items = value.get(key)
        if items is not None and not (
            isinstance(items, list) and all(isinstance(i, str) and i for i in items)
        ):
            raise ValueError(f"metadata.{key} must be a list of strings")
    sla = value.get("sla")
    if sla is not None and not (isinstance(sla, str) and _SLA.match(sla.strip())):
        raise ValueError(
            f"metadata.sla '{sla}' is not a cadence ('daily 06:00', 'hourly') or a duration ('6h')"
        )
    criticality = value.get("criticality")
    if criticality is not None and criticality not in ("low", "medium", "high"):
        raise ValueError("metadata.criticality must be one of: low, medium, high")
    docs = value.get("docs")
    if docs is not None and not (isinstance(docs, str) and re.match(r"^https?://", docs)):
        raise ValueError("metadata.docs must be an http(s) URL")
    return value


#: What an alert rule can be about.
ALERT_EVENTS = ("failure", "quality_gate", "sla_miss", "slow", "sentinel")


class AlertChannel(_Strict):
    """Where an alert goes. Secrets are named by environment variable, never written here."""

    type: Literal["slack", "teams", "webhook", "email"]
    webhook_env: Optional[str] = Field(
        default=None, description="slack/teams: the variable holding the incoming-webhook URL"
    )
    url_env: Optional[str] = Field(
        default=None, description="webhook: the variable holding the URL"
    )
    to: List[str] = Field(default_factory=list, description="email: recipients")

    @model_validator(mode="after")
    def _has_a_destination(self) -> "AlertChannel":
        need = {"slack": "webhook_env", "teams": "webhook_env", "webhook": "url_env"}.get(self.type)
        if need and not getattr(self, need):
            raise ValueError(f"a {self.type} channel needs '{need}' (an environment variable name)")
        if self.type == "email" and not self.to:
            raise ValueError("an email channel needs 'to'")
        from ducta.server_secrets import is_server_secret

        for key in ("webhook_env", "url_env"):
            name = getattr(self, key)
            if name and is_server_secret(name):
                raise ValueError(
                    f"{key}: {name} is one of the server's own secrets, not a webhook URL; "
                    "name the variable that holds the URL"
                )
        return self


class AlertRule(_Strict):
    # Not `on:` — YAML 1.1 reads that key as the boolean true.
    # No `stale`: it was accepted and never sent. A pipeline late for its
    # `metadata.sla` is `sla_miss`.
    when: List[
        Literal[
            "failure",
            "quality_gate",
            "sla_miss",
            "slow",
            "sentinel",
            "stream_failed",
            "stream_stalled",
            "stream_quarantine",
        ]
    ] = Field(
        ...,
        min_length=1,
        description="failure | quality_gate | sla_miss | slow | sentinel (incidents it "
        "escalates or resolves) | stream_failed | stream_stalled | stream_quarantine "
        "(sent while a stream runs)",
    )
    pipelines: List[str] = Field(
        default_factory=lambda: ["*"], description="Pipeline name globs this rule covers"
    )
    channels: List[AlertChannel] = Field(..., min_length=1)


class GovernanceWarnings(_Strict):
    missing_owner: bool = Field(
        default=True,
        description="Report pipelines, and datasets that leave their pipeline (read by another "
        "one, or by none in the project), without metadata.owner",
    )
    missing_contract: bool = Field(
        default=True,
        description="Report output datasets read by another pipeline with no quality block",
    )
    pii: bool = Field(
        default=True,
        description="Report metadata.pii columns a dataset does not state, and datasets built "
        "from personal data that list no metadata.pii of their own (`pii: []` says none)",
    )


class Governance(_Strict):
    """Who may do what where, and what the project expects of itself (ADR 0001 §6)."""

    protected_environments: List[str] = Field(
        default_factory=lambda: ["prod", "production"],
        description="Running here takes the 'pipeline.execute.protected' permission (operator, admin)",
    )
    warnings: GovernanceWarnings = Field(default_factory=GovernanceWarnings)


class SentinelRetry(_Strict):
    max_attempts: int = Field(
        default=2, ge=0, le=5, description="Re-runs of a failed run per incident (0: never)"
    )
    backoff_seconds: List[int] = Field(
        default_factory=lambda: [60, 300],
        description="Wait before each re-run; the last value repeats",
    )


class SentinelWait(_Strict):
    max_wait_minutes: int = Field(
        default=60,
        ge=0,
        le=1440,
        description="How long a run that lacked its upstream's data waits for it to succeed",
    )


class SentinelPropose(_Strict):
    explain: bool = Field(default=True, description="Explain a failure with the AI model")
    fix_draft: bool = Field(
        default=True, description="Draft a fix (never applied) for a code or config failure"
    )
    remote: bool = Field(
        default=False,
        description="Also propose on its own with a remote model (it receives the failing "
        "pipeline's code and error). Off: only a local model proposes unasked",
    )


class SentinelPolicy(_Strict):
    """What Ducta Sentinel may do on its own. Read by ducta-ai (its server and `ducta-ai sentinel watch`);
    the engine ignores it. It never acts in a protected environment."""

    enabled: bool = Field(default=False, description="Watch this project's runs")
    environments: List[str] = Field(
        default_factory=lambda: ["dev"],
        description="Where Sentinel may act (re-run). Never a protected environment",
    )
    pipelines: List[str] = Field(
        default_factory=lambda: ["*"], description="Pipeline name globs it may act on"
    )
    retry_infra: SentinelRetry = Field(default_factory=SentinelRetry)
    wait_for_upstream: SentinelWait = Field(default_factory=SentinelWait)
    rerun_stale: bool = Field(
        default=False, description="Re-run nodes whose code changed since their last success"
    )
    catch_up: bool = Field(default=False, description="Run a pipeline late for its SLA")
    max_actions_per_day: int = Field(
        default=10, ge=0, le=500, description="Re-runs per project and day, at most"
    )
    propose: SentinelPropose = Field(default_factory=SentinelPropose)


class AIPolicy(_Strict):
    """What Ducta's AI features may do with this project, whichever model a machine or
    server has set up (``~/.ducta/ai.toml``). The engine ignores it."""

    enabled: bool = Field(
        default=True,
        description="Allow the AI features (drafts, reviews, explanations, Sentinel's "
        "proposals) on this project",
    )
    remote: bool = Field(
        default=True,
        description="Allow a remote model (it receives the project's configuration and code). "
        "Off: only a local model (Ollama, LM Studio, a server on this machine)",
    )


class Paths(_Strict):
    input: str = Field(..., min_length=1, description="Base directory/URI for input data")
    output: str = Field(..., min_length=1, description="Base directory/URI for output data")


#: Node keys a ``defaults.node`` block may set (every kind has them).
_DEFAULT_NODE_KEYS = frozenset(
    {"retry", "timeout_seconds", "on_missing_input", "fail_fast", "quality", "metadata"}
)


class PipelineDefaults(_Strict):
    """Values every node of one pipeline gets unless it sets its own."""

    node: Dict[str, Any] = Field(
        default_factory=dict,
        description="retry, timeout_seconds, on_missing_input, fail_fast, metadata; and "
        "quality, which only applies to nodes that declare a quality block",
    )
    stream: Dict[str, Any] = Field(
        default_factory=dict,
        description="Defaults for each stream node's `stream:` block (e.g. streaming: {trigger: 10s})",
    )

    @field_validator("node")
    @classmethod
    def _node_keys(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        _reject_unknown(value, set(_DEFAULT_NODE_KEYS), "defaults.node")
        return value

    @field_validator("stream")
    @classmethod
    def _stream_keys(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        _reject_unknown(value, set(StreamSpec.model_fields), "defaults.stream")
        return value


class ProjectDefaults(PipelineDefaults):
    """Project-wide defaults. Precedence: project < pipeline < node < environment."""

    catalog: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description="{glob: dataset keys}: applied to every dataset whose name matches, "
        "in order, under the dataset's own keys. '*' matches all, 'bronze.*' a layer.",
    )

    @field_validator("catalog")
    @classmethod
    def _catalog_keys(cls, value: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        known = set(CatalogEntry.model_fields) | {"schema"} | set(DATASET_ENGINE_KEYS)
        for pattern, keys in value.items():
            _reject_unknown(keys, known, f"defaults.catalog['{pattern}']")
        return value


class ProjectFile(_Strict):
    """``ducta.yaml``."""

    version: Literal[2] = Field(..., description="Configuration format version")
    project: str = Field(..., min_length=1, description="Project name")
    description: Optional[str] = None
    paths: Paths
    settings: Dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Engine settings: every global_config key except input_path/output_path "
            "(see `ducta config schema`). Validated against GlobalConfigSchema."
        ),
    )
    defaults: ProjectDefaults = Field(
        default_factory=ProjectDefaults,
        description="Values datasets and nodes get unless they set their own",
    )
    environments: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Per-environment overrides, deep-merged over the whole project "
            "(settings, paths, catalog, pipelines). Dotted keys address one value: "
            "'pipelines.etl.nodes.load.quality.gate.max_errors: 0'. Lists replace."
        ),
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Free-form project metadata; not read by Ducta"
    )
    governance: Governance = Field(default_factory=Governance)
    alerts: List[AlertRule] = Field(
        default_factory=list,
        description="Who hears about what: failures, quality gates, slow runs, missed SLAs "
        "(ADR 0001). Read by the API server; the engine ignores it.",
    )
    sentinel: SentinelPolicy = Field(
        default_factory=SentinelPolicy,
        description="Ducta Sentinel: incidents for failed and late runs, and the safe re-runs "
        "it may make outside protected environments",
    )
    ai: AIPolicy = Field(
        default_factory=AIPolicy,
        description="Ducta AI: whether its features may run on this project, and whether a "
        "remote model may receive it",
    )

    @model_validator(mode="after")
    def _sentinel_never_acts_in_protected_environments(self) -> "ProjectFile":
        from ducta.project_store.governance import is_protected

        # Compared as the configuration reads names: `PROD` is `prod`.
        protected = list(self.governance.protected_environments)
        clash = sorted(
            e for e in self.sentinel.environments if is_protected(e, protected=protected)
        )
        if clash:
            raise ValueError(
                f"sentinel.environments lists {', '.join(clash)}, a protected environment "
                "(governance.protected_environments): Sentinel only acts outside them"
            )
        return self

    @field_validator("environments")
    @classmethod
    def _environment_names_are_distinct(
        cls, value: Dict[str, Dict[str, Any]]
    ) -> Dict[str, Dict[str, Any]]:
        from ducta.setting.environments import normalize_environment

        seen: Dict[str, str] = {}
        for key in value:
            canonical = normalize_environment(str(key)) or str(key)
            if canonical in seen:
                raise ValueError(
                    f"environments '{seen[canonical]}' and '{key}' both mean '{canonical}'; "
                    "keep one block"
                )
            seen[canonical] = str(key)
        return value

    @field_validator("settings")
    @classmethod
    def _settings_are_known(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        from ducta.setting.schemas import _RUNTIME_GLOBAL_CONFIG_KEYS, GlobalConfigSchema

        reserved = {"input_path": "paths.input", "output_path": "paths.output"}
        for key in value:
            if key in reserved:
                raise ValueError(f"'{key}' is set through '{reserved[key]}', not settings")
            if key == "environments":
                raise ValueError(
                    "environments are declared at the top level ('environments:'), not under settings"
                )
        known = set(GlobalConfigSchema.model_fields) | set(_RUNTIME_GLOBAL_CONFIG_KEYS)
        known -= set(reserved)
        _reject_unknown(value, known, "settings")
        gate = (
            (value.get("quality") or {}).get("gate")
            if isinstance(value.get("quality"), dict)
            else None
        )
        if gate is not None:
            # The project-wide gate is written like a node's (``on_fail``, strict keys).
            GateSpec.model_validate(gate)
        _check_settings_blocks(value)
        mlops = value.get("mlops")
        policy = mlops.get("promotion_policy") if isinstance(mlops, dict) else None
        if policy is not None:
            PromotionPolicySpec.model_validate(policy)
        return value


# ── catalog.yaml ─────────────────────────────────────────────────────────────


class MergeSpec(_Strict):
    keys: List[str] = Field(..., min_length=1)
    when_matched: Union[Literal["update_all", "ignore"], Dict[str, List[str]]] = "update_all"
    when_not_matched: Literal["insert_all", "ignore"] = "insert_all"
    delete_when: Optional[str] = None
    schema_evolution: bool = False


class WriteSpec(_Strict):
    """How a dataset is written, when a node produces it."""

    mode: Optional[Literal["overwrite", "append", "ignore", "error", "merge"]] = Field(
        default=None, description="Default: the writer's default (overwrite)"
    )
    merge: Optional[MergeSpec] = None
    options: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Writer options, when they differ from the reader's 'options'",
    )
    partition: Optional[Union[str, List[str]]] = None
    overwrite_strategy: Optional[Literal["replaceWhere"]] = None
    partition_col: Optional[str] = None
    replace_predicate: Optional[str] = None
    overwrite_schema: Optional[bool] = Field(
        default=None,
        description="Delta: let an overwrite replace the table's schema (default false: a "
        "run whose columns differ from the table's fails and writes nothing)",
    )
    allow_empty: Optional[bool] = Field(
        default=None,
        description="Let a run that produced 0 rows empty this dataset (default false: the "
        "node fails and the dataset keeps what it holds)",
    )
    partition_overwrite: Optional[Literal["static", "dynamic"]] = Field(
        default=None,
        description="With `partition` and mode overwrite: 'static' (default) replaces the whole "
        "dataset; 'dynamic' replaces only the partitions the run wrote and keeps the rest "
        "(files formats; Delta uses overwrite_strategy: replaceWhere or mode merge)",
    )

    @model_validator(mode="after")
    def _partition_overwrite_needs_partitions(self) -> "WriteSpec":
        if self.partition_overwrite != "dynamic":
            return self
        if not self.partition:
            raise ValueError("write.partition_overwrite 'dynamic' needs write.partition: [...]")
        if self.mode not in (None, "overwrite"):
            raise ValueError(
                f"write.partition_overwrite 'dynamic' replaces partitions, so it needs mode "
                f"'overwrite' (got '{self.mode}')"
            )
        if self.overwrite_strategy:
            raise ValueError(
                "write.partition_overwrite 'dynamic' and overwrite_strategy 'replaceWhere' "
                "both choose what an overwrite replaces; set one"
            )
        return self

    @model_validator(mode="after")
    def _merge_needs_spec(self) -> "WriteSpec":
        if self.mode == "merge" and self.merge is None:
            raise ValueError("write.mode 'merge' needs write.merge: {keys: [...]}")
        if self.merge is not None and self.mode != "merge":
            raise ValueError("write.merge is only valid with write.mode 'merge'")
        return self


class ReadSpec(_Strict):
    """Time travel for Delta sources."""

    version: Optional[int] = Field(default=None, ge=0, description="versionAsOf")
    timestamp: Optional[str] = Field(default=None, description="timestampAsOf")


class Incremental(_Strict):
    column: str = Field(..., min_length=1)


class PromotionPolicySpec(_Strict):
    """``settings.mlops.promotion_policy``: the gate a model passes to reach production.

    It was read as a free dictionary: a misspelled key (``min_detla``) was dropped
    and the gate ran without it.
    """

    metric: str = Field(..., min_length=1, description="The model metric compared (val_auc …)")
    min_delta: float = Field(default=0.0, description="How much better the candidate must be")
    compare_to: Literal["current_production", "baseline"] = "current_production"
    higher_is_better: bool = True
    require_schema_match: bool = Field(
        default=False, description="Refuse a candidate whose feature contract differs"
    )


class GateSpec(_Strict):
    """A quality gate: when failing checks stop the pipeline."""

    max_errors: Optional[int] = None
    max_warnings: Optional[int] = None
    min_pass_rate: Optional[float] = None
    required_checks: Optional[List[str]] = None
    score_threshold: Optional[float] = None
    score_weights: Optional[Dict[str, float]] = None
    on_fail: Optional[Literal["skip_downstream", "stop_all", "warn_only"]] = Field(
        default=None, description="What a blocking gate does"
    )
    enabled: Optional[bool] = None
    name: Optional[str] = None
    output: Optional[Dict[str, Any]] = None

    @model_validator(mode="before")
    @classmethod
    def _no_consume_from(cls, value: Any) -> Any:
        # Accepted for a while and read by nothing: a setting that looked applied.
        if isinstance(value, dict) and "consume_from" in value:
            raise ValueError(
                "gate.consume_from is not read by Ducta and had no effect — remove it (a "
                "gate judges the checks of its own block)"
            )
        return value


#: The keys of a checks block; any other key in it is the name of a check.
_CHECKS_BLOCK_KEYS = frozenset(
    {"checks", "gate", "enabled", "fail_fast", "profile", "dataset_name", "output"}
)


class ChecksBlock(_Strict):
    """Checks plus the gate that judges them."""

    checks: Dict[str, Any] = Field(default_factory=dict)
    gate: Optional[GateSpec] = None
    enabled: bool = True
    fail_fast: Optional[bool] = None
    profile: Optional[str] = None
    dataset_name: Optional[str] = Field(
        default=None,
        description="The name its quality reports are stored under (default: the node's "
        "name). The checks run on what the node returns, which every output receives.",
    )
    output: Optional[Dict[str, Any]] = Field(default=None, description="Quality report output")

    @model_validator(mode="before")
    @classmethod
    def _inline_checks(cls, value: Any) -> Any:
        # Checks may be listed directly, next to `gate`, instead of under
        # `checks:`. A near-miss of a block key is a typo, not a check name.
        if not isinstance(value, dict) or "checks" in value:
            return value
        inline = {k: v for k, v in value.items() if k not in _CHECKS_BLOCK_KEYS}
        if not inline:
            return value
        for key in inline:
            close = difflib.get_close_matches(str(key), sorted(_CHECKS_BLOCK_KEYS), n=1, cutoff=0.8)
            if close:
                raise ValueError(
                    f"unknown key '{key}' — did you mean '{close[0]}'? (any other key here "
                    "is read as the name of a check)"
                )
        rest = {k: v for k, v in value.items() if k in _CHECKS_BLOCK_KEYS}
        return {**rest, "checks": inline}

    @field_validator("checks")
    @classmethod
    def _shorthand(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        # `not_empty: true` is shorthand for `not_empty: {}`; `false` disables.
        out: Dict[str, Any] = {}
        for name, entry in value.items():
            if entry is True or entry is None:
                out[name] = {}
            elif entry is False:
                out[name] = {"enabled": False}
            elif isinstance(entry, dict):
                out[name] = entry
            else:
                raise ValueError(f"check '{name}': expected a mapping or true/false")
        return out


#: Format-specific dataset keys the engine reads, beyond the named fields
#: below. One list, here, rather than scattered `config.get` calls nobody
#: can enumerate — a key not in it is an error with a suggestion.
DATASET_ENGINE_KEYS = frozenset(
    {
        # Unity Catalog / metastore
        "catalog_name",
        "schema_name",
        "uc_table_mode",
        "optimize",
        "vacuum",
        "vacuum_retention_hours",
        "auto_enable_cdf",
        "partition_filter",
        "partition_columns",
        # file formats
        "file_format",
        "rowTag",
        "json_schema",
        "parse_json",
        # query / JDBC / REST sources
        "query",
        "max_records",
        "url_params",
        "url_param_separator",
        "default_url_params",
        # pandas / pickle
        "use_pandas",
        "to_dataframe",
        "allow_untrusted_pickle",
    }
)


class CatalogEntry(_Strict):
    """One dataset in ``catalog.yaml``."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    format: str = Field(..., min_length=1)
    path: Optional[str] = Field(
        default=None,
        description="File/directory/URI. For an output, omit it to use the conventional "
        "<paths.output>/<env>/<schema>/<sub_folder>/<table> derived from a 3-part name.",
    )
    table: Optional[str] = Field(default=None, description="Catalog table name")
    description: Optional[str] = None
    options: Dict[str, Any] = Field(default_factory=dict)
    schema_def: Optional[str] = Field(default=None, alias="schema")
    incremental: Optional[Incremental] = None
    read: Optional[ReadSpec] = None
    write: Optional[WriteSpec] = None
    quality: Optional[ChecksBlock] = Field(
        default=None,
        description="Contract: validated whenever a node reads this dataset",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Free-form; owner, tags, sla, pii, criticality and docs are recognised. "
        "Not passed to the engine.",
    )

    @field_validator("metadata")
    @classmethod
    def _known_metadata(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        return check_metadata(value)

    @model_validator(mode="after")
    def _extras_are_engine_keys(self) -> "CatalogEntry":
        extras = dict(self.model_extra or {})
        if "checks" in extras:
            raise ValueError(
                "unknown dataset key 'checks' — a dataset's contract is now written under "
                "'quality:' (the same name a node uses)"
            )
        known = set(DATASET_ENGINE_KEYS)
        _reject_unknown(extras, known, "dataset", named=set(type(self).model_fields) | {"schema"})
        return self


# ── pipelines/*.yaml ─────────────────────────────────────────────────────────


class _NodeBase(_Strict):
    description: Optional[str] = None
    outputs: List[str] = Field(default_factory=list)
    after: List[str] = Field(
        default_factory=list,
        description="Nodes to run first when no dataset connects them (data edges are inferred)",
    )
    retry: int = Field(default=0, ge=0, le=10)
    timeout_seconds: Optional[int] = Field(default=None, ge=1, le=86400)
    quality: Optional[ChecksBlock] = Field(
        default=None, description="Checks on this node's outputs, and their gate"
    )
    on_missing_input: Optional[Literal["skip", "fail"]] = None
    fail_fast: Optional[bool] = None
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Free-form; owner, tags, sla, pii, criticality and docs are recognised",
    )

    @field_validator("metadata")
    @classmethod
    def _known_metadata(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        return check_metadata(value)


_REGISTRY_STAGES = ("staging", "production", "archived")
#: What a serving node without ``run`` executes.
BUILTIN_SCORER = "ducta.mlrun.serving:predict"


class ModelRef(_Strict):
    """The model a ``serving`` (or ``evaluation``) node scores with.

    Resolved once per run: ``stage: production`` names whichever version is in
    production when the run starts, and that version — not the stage — is what the
    run uses and the certificate records.
    """

    source: Literal["ducta", "mlflow"] = Field(
        default="ducta", description="ducta (Ducta's model registry) | mlflow"
    )
    name: Optional[str] = Field(default=None, description="Registered model name (source: ducta)")
    stage: Optional[str] = Field(
        default=None, description="staging | production | archived (source: ducta)"
    )
    version: Optional[int] = Field(default=None, ge=1, description="Exact version (source: ducta)")
    uri: Optional[str] = Field(
        default=None,
        description="models:/<name>@<alias> or models:/<name>/<version> (source: mlflow)",
    )
    trust_artifact: bool = Field(
        default=False,
        description="Allow loading a pickle/joblib artifact. Loading one executes it, so "
        "only set this for models your own pipelines registered.",
    )
    features: Optional[List[str]] = Field(
        default=None,
        description="Columns passed to the model. Default: the model's registered input "
        "schema (source: ducta) or every input column (source: mlflow).",
    )
    output_col: str = Field(default="prediction", description="Column the prediction goes to")
    output_type: Optional[Literal["double", "long", "string", "boolean"]] = Field(
        default=None,
        description="Spark type of output_col. Default: inferred from one row in batch; "
        "double on a stream, which cannot be sampled.",
    )
    method: Literal["predict", "predict_proba", "decision_function", "score_samples"] = Field(
        default="predict",
        description="Model method the built-in scorer calls. predict_proba keeps the "
        "positive-class probability of a binary classifier.",
    )

    @field_validator("stage")
    @classmethod
    def _known_stage(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        text = value.strip().lower()
        if text not in _REGISTRY_STAGES:
            close = difflib.get_close_matches(text, _REGISTRY_STAGES, n=1, cutoff=0.6)
            hint = f" — did you mean '{close[0]}'?" if close else ""
            raise ValueError(
                f"unknown model stage '{value}'{hint} (one of: {', '.join(_REGISTRY_STAGES)})"
            )
        return text

    @model_validator(mode="after")
    def _one_way_to_name_a_model(self) -> "ModelRef":
        if self.source == "mlflow":
            stray = [k for k in ("name", "stage", "version") if getattr(self, k) is not None]
            if stray:
                raise ValueError(
                    f"model: {', '.join(stray)} apply to source: ducta; an MLflow model is "
                    "named by its uri (models:/<name>@<alias> or models:/<name>/<version>)"
                )
            if not self.uri or not self.uri.startswith("models:/"):
                raise ValueError(
                    "model: source: mlflow needs uri: models:/<name>@<alias> or "
                    "models:/<name>/<version>"
                )
            return self
        if self.uri is not None:
            raise ValueError("model: uri applies to source: mlflow; a Ducta model is named by name")
        if not self.name:
            raise ValueError("model: name is required")
        if (self.stage is None) == (self.version is None):
            raise ValueError(
                "model: set exactly one of stage (e.g. production) or version (e.g. 3)"
            )
        return self


class TransformNode(_NodeBase):
    kind: Literal["transform"] = "transform"
    run: Optional[str] = Field(
        default=None,
        description="'package.module:function'. A serving node may omit it to use the "
        "built-in scorer (ducta.mlrun.serving:predict).",
    )
    inputs: Union[Dict[str, str], List[str]] = Field(
        default_factory=list,
        description="{parameter: dataset} (preferred) or [dataset, ...] passed positionally",
    )
    input_checks: Dict[str, ChecksBlock] = Field(
        default_factory=dict,
        description="Checks on one input, for this node only (a catalog dataset's 'quality' applies everywhere)",
    )
    run_in_process: bool = False
    execution_mode: Optional[str] = None
    execution_mode_max_rows: Optional[int] = None
    ml_stage: Optional[str] = Field(
        default=None,
        description="feature_engineering | training | evaluation | serving. A training or "
        "evaluation node must apply the pipeline's split.",
    )
    split: Optional[Dict[str, Any]] = Field(
        default=None,
        description="This node's train/test split; overrides the pipeline's. The node must "
        "apply it with ducta.mlrun.split_dataframe.",
    )
    hyperparams: Optional[Dict[str, Any]] = None
    model_version: Optional[str] = None
    model: Optional[ModelRef] = Field(
        default=None,
        description="The registered model this node scores with (ml_stage: serving or "
        "evaluation); delivered as ml_context.model",
    )
    metrics: Optional[Any] = None

    @field_validator("ml_stage")
    @classmethod
    def _known_stage(cls, value: Optional[str]) -> Optional[str]:
        return _check_ml_stage(value)

    @field_validator("split")
    @classmethod
    def _valid_split(cls, value: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return _check_split(value)

    @field_validator("run")
    @classmethod
    def _run_is_module_function(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        module, sep, function = value.partition(":")
        if not sep or not module.strip() or not function.strip():
            raise ValueError(f"run must be 'module:function', got {value!r}")
        return value

    @model_validator(mode="after")
    def _serving_has_a_model(self) -> "TransformNode":
        stage = str(self.ml_stage) if self.ml_stage is not None else None
        if stage == "serving" and self.model is None:
            raise ValueError(
                "ml_stage: serving needs model: {name: ..., stage: production} "
                "(or source: mlflow with a uri)"
            )
        if self.model is not None and stage not in ("serving", "evaluation"):
            raise ValueError(
                "model: applies to ml_stage: serving or evaluation"
                + (f", not '{stage}'" if stage else "; set ml_stage")
            )
        if self.run is None and stage != "serving":
            raise ValueError(
                "run is required ('module:function'); only a serving node may omit it "
                "to use the built-in scorer"
            )
        return self


class IngestSpec(_Strict):
    source: Optional[str] = Field(
        default=None, description="Name of the connection, as declared in the sources file"
    )
    sources: Optional[str] = Field(
        default=None,
        description="Path of the sources file for this node (default: settings.ingestion.sources_path)",
    )
    table: Optional[str] = None
    query: Optional[str] = None
    columns: Optional[List[str]] = None
    where: Optional[str] = None
    incremental: Optional[Incremental] = Field(
        default=None,
        description="{column: …}: read only the run's --start-date/--end-date window of that "
        "column (the source filters it, so a daily run costs a day). Without dates the run "
        "reads everything.",
    )
    options: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("options")
    @classmethod
    def _options_leave_the_statement_alone(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        from ducta.gate.gateway.connector import reserved_read_options

        reserved = reserved_read_options(value)
        if reserved:
            raise ValueError(
                f"options cannot set {', '.join(reserved)}: the connection comes from `source` and "
                "the statement from `table`/`query`, which Ducta checks before running them"
            )
        return value


class IngestNode(_NodeBase):
    kind: Literal["ingest"]
    ingest: IngestSpec


_TRIGGER_TYPES = ("processing_time", "once", "continuous", "available_now", "adaptive")
_INTERVAL_UNITS = {
    "s": "seconds",
    "sec": "seconds",
    "secs": "seconds",
    "second": "seconds",
    "seconds": "seconds",
    "m": "minutes",
    "min": "minutes",
    "mins": "minutes",
    "minute": "minutes",
    "minutes": "minutes",
    "h": "hours",
    "hr": "hours",
    "hour": "hours",
    "hours": "hours",
}


def _normalise_trigger(value: Any) -> Dict[str, Any]:
    """``10s`` / ``5 minutes`` / ``available_now`` / ``{type, interval}`` → ``{type, interval}``."""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("available_now", "once", "adaptive"):
            return {"type": text}
        match = re.fullmatch(r"(\d+)\s*([a-z]+)", text)
        if match and match.group(2) in _INTERVAL_UNITS:
            return {
                "type": "processing_time",
                "interval": f"{match.group(1)} {_INTERVAL_UNITS[match.group(2)]}",
            }
        raise ValueError(
            f"trigger {value!r} is not an interval ('10s', '5 minutes'), 'available_now', "
            "'once' or 'adaptive'; use {type: ..., interval: ...} for a continuous trigger"
        )
    if not isinstance(value, dict):
        raise ValueError("trigger must be an interval like '10s' or a {type, interval} mapping")
    unknown = sorted(set(value) - {"type", "interval"})
    if unknown:
        raise ValueError(f"trigger accepts 'type' and 'interval', not {unknown}")
    kind = value.get("type", "processing_time")
    if kind not in _TRIGGER_TYPES:
        raise ValueError(f"trigger type {kind!r} is not one of {list(_TRIGGER_TYPES)}")
    if kind in ("processing_time", "continuous") and not value.get("interval"):
        raise ValueError(f"a '{kind}' trigger needs an 'interval' (e.g. '10 seconds')")
    return dict(value)


class Watermark(_Strict):
    column: str = Field(..., min_length=1)
    delay: Optional[str] = Field(default=None, description="e.g. '30 seconds' (default 10 seconds)")


class StreamingSpec(_Strict):
    """How a stream node runs. Every key is optional: the engine fills in the rest.

    Defaults: ``checkpoint_location`` under the output path, ``query_name`` from the
    pipeline and node name, ``output_mode: append``, ``trigger: 10 seconds``.
    """

    checkpoint_location: Optional[str] = Field(
        default=None, description="One per node: nodes sharing one corrupt each other's offsets"
    )
    trigger: Optional[Union[str, Dict[str, Any]]] = Field(
        default=None,
        description="'10s' | '5 minutes' | 'available_now' | 'once' | 'adaptive' | {type, interval}",
    )
    output_mode: Optional[Literal["append", "update", "complete"]] = None
    query_name: Optional[str] = None
    watermark: Optional[Watermark] = Field(
        default=None, description="Event-time watermark on the input"
    )
    options: Optional[Dict[str, Any]] = None
    shuffle_partitions: Optional[int] = Field(default=None, ge=1)

    @field_validator("trigger")
    @classmethod
    def _trigger(cls, value: Any) -> Optional[Dict[str, Any]]:
        return None if value is None else _normalise_trigger(value)


class StreamTransform(_Strict):
    """A registered streaming transform: ``fn(df)`` or ``fn(df, params)``."""

    key: str = Field(..., min_length=1, description="The name it was registered under")
    module: Optional[str] = Field(
        default=None,
        description="Imported (and its register_transforms() called) before the lookup",
    )
    params: Optional[Dict[str, Any]] = None


class StreamInput(_Strict):
    """A stream's source: ``kafka``, ``file_stream``, ``delta_stream``, ..."""

    format: Optional[str] = Field(default=None, min_length=1)
    options: Dict[str, Any] = Field(default_factory=dict)
    path: Optional[str] = None
    file_format: Optional[str] = Field(
        default=None, description="file_stream: the files' format (json, parquet, ...)"
    )
    schema_def: Optional[str] = Field(
        default=None,
        alias="schema",
        description="file_stream: DDL schema; a stream cannot infer it",
    )
    parse_json: Optional[bool] = None
    json_schema: Optional[Any] = None
    auto_enable_cdf: Optional[bool] = None


#: Keys of a stream node's ``streaming:`` block that people put elsewhere.
_STREAMING_KEYS = {
    "checkpoint_location": "checkpoint_location",
    "checkpointLocation": "checkpoint_location",
    "trigger": "trigger",
    "output_mode": "output_mode",
    "outputMode": "output_mode",
    "query_name": "query_name",
    "queryName": "query_name",
    "watermark": "watermark",
}


def _misplaced_streaming_keys(value: Any, where: str) -> None:
    if isinstance(value, dict):
        for key in value:
            if key in _STREAMING_KEYS:
                raise ValueError(
                    f"'{key}' belongs in the node's 'streaming:' block, not in {where} "
                    f"(streaming: {{{_STREAMING_KEYS[key]}: ...}})"
                )


class StreamMergeSpec(MergeSpec):
    """``merge:`` of a stream sink: the catalog's block, plus in-batch dedupe."""

    dedupe_order_by: Optional[str] = Field(
        default=None,
        min_length=1,
        description="Keep the row with the highest value of this column per key "
        "(default: a batch with a repeated key fails)",
    )


class StreamOutput(_Strict):
    """A stream's sink: ``delta``, ``parquet``, ``kafka``, ..."""

    format: Optional[str] = Field(default=None, min_length=1)
    path: Optional[str] = None
    options: Dict[str, Any] = Field(default_factory=dict)
    partitionBy: Optional[Union[str, List[str]]] = None
    mode: Optional[Literal["append", "merge"]] = Field(
        default=None, description="append (default) | merge: upsert each batch by merge.keys"
    )
    merge: Optional[StreamMergeSpec] = None

    @model_validator(mode="after")
    def _merge_needs_spec(self) -> "StreamOutput":
        if self.mode == "merge":
            if self.merge is None:
                raise ValueError("output.mode 'merge' needs output.merge: {keys: [...]}")
            if (self.format or "").lower() != "delta":
                raise ValueError("output.mode 'merge' needs format: delta")
        elif self.merge is not None:
            raise ValueError("output.merge is only valid with output.mode 'merge'")
        return self

    @model_validator(mode="before")
    @classmethod
    def _no_run_settings(cls, value: Any) -> Any:
        _misplaced_streaming_keys(value, "output")
        options = value.get("options") if isinstance(value, dict) else None
        # Spark options are case-insensitive; this one would replace the node's checkpoint.
        if isinstance(options, dict) and any(
            str(key).lower() == "checkpointlocation" for key in options
        ):
            raise ValueError(
                "'checkpointLocation' belongs in the node's 'streaming:' block, not in "
                "output.options (streaming: {checkpoint_location: ...})"
            )
        return value


class StreamQuarantine(_Strict):
    """Rows of each batch that must not reach the sink, set aside with the reason."""

    reject_when: str = Field(
        ..., min_length=1, description="SQL predicate over one row, e.g. 'amount < 0'"
    )
    path: Optional[str] = Field(
        default=None,
        description="Where the rows go, in the sink's format "
        "(default: <output_path>/<environment>/quarantine/<pipeline>/<node>)",
    )

    @field_validator("reject_when")
    @classmethod
    def _plain_predicate(cls, value: str) -> str:
        from ducta.gate.sql import validate_predicate

        validate_predicate(value)
        return value


class StreamSpec(_Strict):
    """Structured Streaming node: where it reads, what it applies, where it writes."""

    transform: Optional[Union[str, StreamTransform]] = Field(
        default=None, description="A registered transform: its name, or {key, module, params}"
    )
    model: Optional[ModelRef] = Field(
        default=None,
        description="A registered model to score each micro-batch with: handed to the "
        "transform as ml_context, or applied by the built-in scorer when there is none. "
        "Resolved when the query starts; a restart resolves it again.",
    )
    lookups: Dict[str, str] = Field(
        default_factory=dict,
        description="The static side of a stream-static join: {parameter: catalog dataset}. "
        "Each reaches the transform as params[parameter] = {dataset, format, path, options} "
        "(read it with ducta.stream.read_lookup), re-read on every micro-batch.",
    )
    input: Union[str, StreamInput] = Field(
        default_factory=StreamInput,
        description="A catalog dataset's name (Ducta connects it to the node writing it), "
        "or a source: {format, path, options, ...}",
    )
    output: Union[str, StreamOutput] = Field(
        default_factory=StreamOutput,
        description="A catalog dataset's name (nodes reading it are connected to this "
        "stream), or a sink: {format, path, options, ...}",
    )
    quarantine: Optional[StreamQuarantine] = Field(
        default=None,
        description="Rows matching reject_when, and whole batches the node's quality gate "
        "blocks, go to a quarantine table instead of the sink",
    )
    streaming: StreamingSpec = Field(default_factory=StreamingSpec)

    @model_validator(mode="before")
    @classmethod
    def _run_settings_live_in_streaming(cls, value: Any) -> Any:
        _misplaced_streaming_keys(value, "stream")
        return value

    @field_validator("input", "output")
    @classmethod
    def _dataset_name(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("a dataset name cannot be empty")
        return value

    @model_validator(mode="after")
    def _lookups_go_to_the_transform(self) -> "StreamSpec":
        if not self.lookups:
            return self
        if self.transform is None:
            raise ValueError(
                "lookups are handed to the transform (params), so they need a transform: "
                "stream: {transform: {key: ..., module: ...}}"
            )
        params = self.transform.params if isinstance(self.transform, StreamTransform) else None
        clash = sorted(set(self.lookups) & set(params or {}))
        if clash:
            raise ValueError(
                f"{', '.join(repr(c) for c in clash)} is both a lookup and a transform "
                "parameter — a lookup reaches the transform as params[<name>]; rename one"
            )
        for name, dataset in self.lookups.items():
            if not isinstance(dataset, str) or not dataset.strip():
                raise ValueError(f"lookup '{name}' must name a catalog dataset")
        return self

    @property
    def input_dataset(self) -> Optional[str]:
        """The catalog dataset this stream reads, when its input names one."""
        return self.input if isinstance(self.input, str) else None

    @property
    def output_dataset(self) -> Optional[str]:
        """The catalog dataset this stream writes, when its output names one."""
        return self.output if isinstance(self.output, str) else None


class StreamNode(_NodeBase):
    kind: Literal["stream"]
    stream: StreamSpec

    @model_validator(mode="after")
    def _writes_through_its_output(self) -> "StreamNode":
        # `outputs:` used to replace the sink in the compiled node: the query then
        # had nowhere to write ("writes ?" in `ducta stream plan`).
        if self.outputs:
            name = self.outputs[0]
            raise ValueError(
                "a stream node writes through 'stream.output', not 'outputs:' — write "
                f"'stream: {{output: {name}}}' to write the catalog dataset '{name}'"
            )
        return self


Node = Annotated[Union[TransformNode, IngestNode, StreamNode], Field(discriminator="kind")]


_DURATION = re.compile(r"^(\d+)([smhd])$")


def duration_seconds(text: str) -> int:
    """``90s``, ``30m``, ``6h``, ``2d`` in seconds."""
    match = _DURATION.match(str(text).strip().lower())
    if not match:
        raise ValueError(f"'{text}' is not a duration (90s, 30m, 6h, 2d)")
    return int(match.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]


class RetrainSpec(_Strict):
    """``retrain:`` on a scoring pipeline: which pipeline Ducta runs when its checks fail.

    After a successful run whose quality results include a failed check named in
    ``when`` (``prediction_drift`` by default), Ducta runs ``run`` in the same
    environment. The new model reaches production only through
    ``settings.mlops.promotion_policy``.
    """

    run: str = Field(..., min_length=1, description="The training pipeline to run")
    when: List[str] = Field(
        default_factory=lambda: ["prediction_drift"],
        min_length=1,
        description="Names of the checks whose failure triggers it",
    )
    cooldown: Optional[str] = Field(
        default=None,
        description=(
            "Not again until this long after the last successful run of `run`, or the "
            "last retrain whatever its outcome (6h, 1d)"
        ),
    )

    @field_validator("cooldown")
    @classmethod
    def _a_duration(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            duration_seconds(value)
        return value


class PipelineFile(_Strict):
    """``pipelines/<name>.yaml``. The pipeline's name is the file's stem."""

    description: Optional[str] = None
    extends: Optional[str] = Field(
        default=None,
        description="A pipeline template: a file under the project root (e.g. "
        "'templates/ml_xgboost'). Its keys sit under this file's own; ${params.x} in it "
        "is filled from `params`.",
    )
    params: Dict[str, Any] = Field(
        default_factory=dict, description="Values for the template's ${params.x} placeholders"
    )
    defaults: PipelineDefaults = Field(
        default_factory=PipelineDefaults,
        description="Values every node of this pipeline gets unless it sets its own",
    )
    type: Optional[Literal["batch", "ml", "hybrid", "streaming"]] = Field(
        default=None,
        description="Optional: deduced from the nodes — only stream nodes: streaming; "
        "stream and other nodes: hybrid; a node with ml_stage or model: ml; otherwise "
        "batch. Declared, it must agree with the nodes.",
    )
    requires_dates: bool = True
    depends_on: List[str] = Field(
        default_factory=list, description="Pipelines to run before this one (chains)"
    )
    retrain: Optional[RetrainSpec] = Field(
        default=None,
        description="Run a training pipeline when one of these checks fails (scoring pipelines)",
    )
    reuse_if_materialized: Optional[bool] = None
    spark_config: Optional[Dict[str, Any]] = None
    split: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Train/test split for the pipeline's training and evaluation nodes "
        "(ml_stage: training | evaluation), which must apply it.",
    )
    hyperparams: Optional[Dict[str, Any]] = None
    hyperparams_config: Optional[Union[str, Dict[str, Any]]] = None
    model_version: Optional[str] = None
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Free-form; owner, tags, sla, pii, criticality and docs are recognised",
    )
    # May be empty: the API creates a pipeline, then adds nodes to it. Running
    # an empty pipeline still fails preflight.
    nodes: Dict[str, Node] = Field(default_factory=dict)

    @field_validator("split")
    @classmethod
    def _valid_split(cls, value: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return _check_split(value)

    @field_validator("metadata")
    @classmethod
    def _known_metadata(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        return check_metadata(value)

    @model_validator(mode="after")
    def _deduce_type(self) -> "PipelineFile":
        # Assigned without validation so `model_fields_set` keeps telling a declared
        # type from a deduced one.
        if self.type is None:
            object.__setattr__(self, "type", deduced_pipeline_type(self.nodes.values()))
        return self

    @field_validator("nodes", mode="before")
    @classmethod
    def _default_kind(cls, value: Any) -> Any:
        # `kind` defaults to transform; pydantic's discriminated unions need it
        # present, so fill it in before validation.
        if isinstance(value, dict):
            return {
                name: (
                    {"kind": "transform", **node}
                    if isinstance(node, dict) and "kind" not in node
                    else node
                )
                for name, node in value.items()
            }
        return value


# ── helpers ──────────────────────────────────────────────────────────────────


def deduced_pipeline_type(nodes: Any) -> str:
    """The pipeline type its nodes call for: the executor that can run them.

    Only stream nodes: ``streaming``; stream and other nodes: ``hybrid``; a node with an
    ``ml_stage`` or a ``model``: ``ml``; otherwise ``batch``.
    """
    nodes = list(nodes)
    streams = [n for n in nodes if isinstance(n, StreamNode)]
    if streams:
        return "streaming" if len(streams) == len(nodes) else "hybrid"
    if any(
        isinstance(n, TransformNode) and (n.ml_stage is not None or n.model is not None)
        for n in nodes
    ):
        return "ml"
    return "batch"


def _check_ml_stage(value: Optional[str]) -> Optional[str]:
    """``ml_stage`` is one of the engine's stages; a typo would quietly free a training
    node from applying its split."""
    if value is None:
        return value
    from ducta.setting.schemas import MLStage

    stages = [s.value for s in MLStage]
    text = str(getattr(value, "value", value))
    if text not in stages:
        close = difflib.get_close_matches(text, stages, n=1, cutoff=0.6)
        hint = f" — did you mean '{close[0]}'?" if close else ""
        raise ValueError(f"unknown ml_stage '{text}'{hint} (one of: {', '.join(stages)})")
    return text


def _check_split(value: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A split is checked as strictly as the rest of the file: an unknown key (a
    misspelt ``stratify_col``) is an error, not a setting the engine never reads."""
    if value is None:
        return value
    if not isinstance(value, dict):
        raise ValueError("split must be a mapping, e.g. {method: random, test_size: 0.2}")
    from ducta.setting.schemas import SplitConfig

    _reject_unknown(value, set(SplitConfig.model_fields), "split")
    SplitConfig.model_validate(value)
    return value


#: The keys anything reads from ``settings.mlops``.
#: The keys anything reads from each block of ``settings``, and where. A block used to
#: accept any key and ignore the ones nothing reads (``mlflow.tracking_urii`` left MLflow
#: on its default); a key outside these sets is now an error. Guarded both ways by
#: tests/setting/test_settings_blocks_are_read.py: add a key here when code reads it.
SETTINGS_BLOCK_KEYS: Dict[str, frozenset] = {
    # core/settings.py (enabled), mlrun/model_registry.py (promotion_policy),
    # console/mlops_commands.py and the server's mlops routes (storage_path)
    "mlops": frozenset({"enabled", "promotion_policy", "storage_path"}),
    # core/settings.py (enabled), mlrun/mlflow.py, mlrun/serving.py (tracking_uri,
    # registry_uri: where a `source: mlflow` model is looked up)
    "mlflow": frozenset(
        {
            "enabled",
            "experiment_name",
            "tracking_uri",
            "registry_uri",
            "tags",
            "artifact_location",
            "enable_autolog",
            "nested_runs",
            "required",
        }
    ),
    # core/settings.py
    "run_lock": frozenset(
        {"enabled", "backend", "dir", "ttl_seconds", "on_conflict", "wait_timeout_seconds"}
    ),
    # core/settings.py
    "chain": frozenset({"reuse_materialized", "staleness_check", "state_dir", "on_gate_blocked"}),
    # core/execution/ingestion.py, setting/contexts.py, setting/connections.py
    "ingestion": frozenset({"sources_path"}),
    # setting/validators.py FormatPolicy
    "format_policy": frozenset(
        {"supported_inputs", "supported_outputs", "compatibility_map", "checkpoint_required_inputs"}
    ),
    # core/execution/quality.py, core/executors/base.py (output, global_summary: an older
    # spelling still honoured), check/profiles.py, core/certificate.py (extensions)
    "quality": frozenset({"enabled", "output", "profiles", "gate", "extensions", "global_summary"}),
}

#: What a block's keys are not for, said in the error.
_BLOCK_HINTS = {
    "mlops": "; the backend and its tuning are DUCTA_MLOPS_* environment variables",
}


def _check_settings_blocks(settings: Dict[str, Any]) -> None:
    """A key of a ``settings`` block that nothing reads is an error, not a no-op."""
    from ducta.setting.schemas import GlobalConfigSchema

    if "ml_info" in settings:
        raise ValueError(
            "settings.ml_info is set by Ducta for each run, not in ducta.yaml — remove it "
            "(a pipeline's ML settings are split, hyperparams, model_version...)"
        )
    for block, known in SETTINGS_BLOCK_KEYS.items():
        values = settings.get(block)
        if not isinstance(values, dict):
            continue
        for key in values:
            if key in known:
                continue
            flat = f"{block}_{key}"
            if flat in GlobalConfigSchema.model_fields:
                raise ValueError(
                    f"settings.{block}.{key} is not read — write it as settings.{flat}"
                )
            close = difflib.get_close_matches(str(key), sorted(known), n=1, cutoff=0.6)
            hint = f" — did you mean '{close[0]}'?" if close else ""
            raise ValueError(
                f"unknown settings.{block} key '{key}'{hint} (it reads only "
                f"{', '.join(sorted(known))}{_BLOCK_HINTS.get(block, '')})"
            )


def _reject_unknown(
    values: Dict[str, Any], known: set, where: str, named: Optional[set] = None
) -> None:
    candidates = sorted(known | (named or set()))
    for key in values:
        if key in known:
            continue
        close = difflib.get_close_matches(str(key), candidates, n=1, cutoff=0.75)
        hint = f" — did you mean '{close[0]}'?" if close else ""
        raise ValueError(f"unknown {where} key '{key}'{hint}")


def _with_check_params(document: Dict[str, Any]) -> Dict[str, Any]:
    """Teach a schema's ``ChecksBlock`` the parameters of every built-in check.

    A block accepts its checks under ``checks:`` or directly beside ``gate``, so
    the parameters are published at both places; any other name is a custom check.
    """
    from ducta.check.params import CHECK_PARAMS, json_schema_for_entry

    block = (document.get("$defs") or {}).get("ChecksBlock")
    if block is None:
        return document
    entries = {name: json_schema_for_entry(name, params) for name, params in CHECK_PARAMS.items()}
    custom = {"anyOf": [{"type": "boolean"}, {"type": "null"}, {"type": "object"}]}
    block["properties"]["checks"] = {
        "type": "object",
        "description": "Checks by name: {check: true | {parameters}}",
        "properties": entries,
        "additionalProperties": custom,
    }
    block["properties"].update(entries)
    block["additionalProperties"] = custom
    return document


def _with_node_templates(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Let a pipeline's node be ``use: <template>`` + ``with``: the loader expands it."""
    nodes = schema.get("properties", {}).get("nodes")
    if isinstance(nodes, dict) and isinstance(nodes.get("additionalProperties"), dict):
        node = nodes["additionalProperties"]
        nodes["additionalProperties"] = {
            "if": {"type": "object", "required": ["use"]},
            "then": {
                "type": "object",
                "properties": {
                    "use": {"type": "string", "description": "A template in templates/nodes/"},
                    "with": {"type": "object", "description": "The template's parameters"},
                },
            },
            "else": node,
        }
    return schema


class QualityBlocks(_Strict):
    """A node's checks, in ``quality/pipelines/<pipeline>/<node>.*`` (or, per node, in
    ``quality/pipelines/<pipeline>.*``): the same blocks a node takes."""

    quality: Optional[ChecksBlock] = Field(
        default=None, description="Checks on what the node returns, and their gate"
    )
    input_checks: Dict[str, ChecksBlock] = Field(
        default_factory=dict,
        description="Checks on one input, for this node only (replaces its contract)",
    )


def _quality_file_schemas() -> Dict[str, Any]:
    """Editor schemas of the two quality-file kinds (one node; a pipeline's nodes)."""
    node = _with_check_params(QualityBlocks.model_json_schema())
    defs = node.pop("$defs", {})
    node["description"] = "quality/pipelines/<pipeline>/<node>: this node's checks"
    return {
        "quality_node": {**node, "$defs": defs},
        "quality_pipeline": {
            "type": "object",
            "description": "quality/pipelines/<pipeline>: node name → its checks",
            "additionalProperties": node,
            "$defs": defs,
        },
    }


def json_schema() -> Dict[str, Any]:
    """JSON Schema for the file kinds, for editor autocompletion."""
    from ducta.mlrun.hyperparams import search_config_json_schema
    from ducta.setting.schemas import QualityProfileSchema

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Ducta project configuration (format 2)",
        "$defs": {
            "project": _with_check_params(ProjectFile.model_json_schema()),
            "catalog": {
                "type": "object",
                "additionalProperties": _with_check_params(CatalogEntry.model_json_schema()),
            },
            "pipeline": _with_node_templates(_with_check_params(PipelineFile.model_json_schema())),
            # The search file a pipeline's hyperparams_config names.
            "hyperparams": search_config_json_schema(),
            # A pipeline's checks kept outside its file (quality/pipelines/...).
            **_quality_file_schemas(),
            "pipeline_template": {
                "type": "object",
                "description": "templates/pipelines/<name>.yaml: a subpipeline, used as "
                "`use: pipeline:<name>` (ADR 0001 §3)",
                "required": ["nodes"],
                "additionalProperties": False,
                "properties": {
                    "description": {"type": "string"},
                    "params": {"type": "object"},
                    "nodes": {
                        "type": "object",
                        "description": "Nodes, names and datasets may use ${params.x}",
                    },
                    "catalog": {
                        "type": "object",
                        "description": "Entries for the datasets it writes",
                    },
                },
            },
            "node_template": {
                "type": "object",
                "description": "templates/nodes/<name>.yaml: a reusable node (ADR 0001 §3)",
                "required": ["node"],
                "additionalProperties": False,
                "properties": {
                    "description": {"type": "string"},
                    "params": {
                        "type": "object",
                        "description": "name: default, or {type, default, description}; "
                        "no default means the instance must set it in 'with'",
                    },
                    "node": {
                        "type": "object",
                        "description": "The node, with ${params.<name>} placeholders",
                    },
                },
            },
            "profiles": {
                "type": "object",
                "description": "quality/profiles.yaml: reusable named sets of checks",
                "additionalProperties": _with_check_params(
                    QualityProfileSchema.model_json_schema()
                ),
            },
        },
    }
