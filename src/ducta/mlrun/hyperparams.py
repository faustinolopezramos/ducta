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

import difflib
import itertools
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union, cast

from loguru import logger


class HyperparamConfigError(ValueError):
    """Raised when the hyperparameter configuration is invalid."""


ParamGrid = Dict[str, Sequence[Union[str, int, float]]]
"""sklearn-style param_grid: ``{param_name: [values]}``."""

Distribution = Dict[str, Any]


class IntegerRange:
    """Whole numbers in ``[low, high]`` on a ``step`` grid, uniform or log-uniform.

    Quacks like a ``scipy.stats`` frozen distribution (``rvs(random_state=...)``), so
    ``RandomizedSearchCV`` and the random strategy sample it unchanged. A ``{min: 50,
    max: 300}`` range is whole numbers under ``grid``; sampling it as floats gave
    ``n_estimators=259.01`` that sklearn rejects.
    """

    def __init__(self, low: int, high: int, step: int = 1, log: bool = False) -> None:
        self.low, self.high, self.step, self.log = int(low), int(high), int(step), bool(log)

    def rvs(self, size: Any = None, random_state: Any = None) -> Any:
        import numpy as np

        rng = (
            random_state
            if isinstance(random_state, np.random.RandomState)
            else np.random.RandomState(random_state)
        )
        count = (self.high - self.low) // self.step
        if self.log and self.low > 0 and self.high > self.low:
            raw = float(np.exp(rng.uniform(math.log(self.low), math.log(self.high))))
            index = min(count, max(0, int(round((raw - self.low) / self.step))))
        else:
            index = int(rng.randint(0, count + 1))
        return self.low + index * self.step


"""sklearn-style distribution dict for RandomizedSearchCV."""


class HyperparamConfig:
    """Validated hyperparameter search configuration."""

    VALID_ALGORITHMS = ("grid", "random", "bayesian")
    VALID_PRUNERS = ("median", "hyperband", "none")
    VALID_DIRECTIONS = ("maximize", "minimize")
    #: Every key a search configuration may hold; any other was ignored before.
    KEYS = (
        "algorithm",
        "cv_folds",
        "n_trials",
        "objective",
        "search_space",
        "storage",
        "pruner",
        "study_name",
    )
    OBJECTIVE_KEYS = ("metric", "type")

    def __init__(
        self,
        algorithm: str = "grid",
        cv_folds: int = 5,
        n_trials: Optional[int] = None,
        objective: Optional[Dict[str, str]] = None,
        search_space: Optional[Dict[str, Any]] = None,
        storage: Optional[str] = None,
        pruner: Optional[str] = None,
        study_name: Optional[str] = None,
    ) -> None:
        algorithm = algorithm.lower()
        if algorithm not in self.VALID_ALGORITHMS:
            raise HyperparamConfigError(
                f"Unknown algorithm '{algorithm}'. Valid: {self.VALID_ALGORITHMS}"
            )
        self.algorithm = algorithm
        self.cv_folds = _whole_number("cv_folds", cv_folds, minimum=2)
        if n_trials is not None:
            # `n_trials: 0` used to become the algorithm's default (30 for random).
            n_trials = _whole_number("n_trials", n_trials, minimum=1)
        self.n_trials = n_trials or {"grid": 1, "random": 30, "bayesian": 50}.get(algorithm, 30)
        # No direction is assumed: a missing `objective` used to read as "minimize"
        # here and "maximize" in the search, and a sweep ranked by val_auc picked its
        # worst run. `direction` is None until the configuration states one.
        self.objective = self._valid_objective(objective)
        self.search_space = dict(search_space or {})
        self.storage = storage
        self.study_name = study_name

        self.pruner: Optional[str] = None
        if pruner is not None:
            pruner_normalized = pruner.lower()
            if pruner_normalized not in self.VALID_PRUNERS:
                raise HyperparamConfigError(
                    f"Unknown pruner '{pruner}'. Valid: {self.VALID_PRUNERS}"
                )
            self.pruner = pruner_normalized
        if self.pruner is not None and algorithm != "bayesian":
            logger.warning(
                "pruner='{}' has no effect for algorithm='{}': pruning is only "
                "wired up for the Optuna-backed 'bayesian' strategy.",
                self.pruner,
                algorithm,
            )

        if algorithm == "bayesian":
            try:
                import optuna  # noqa: F401
            except ImportError as exc:
                raise HyperparamConfigError(
                    "Bayesian search requires 'optuna'. Install with: pip install optuna"
                ) from exc

        self._validate_specs()
        self._validate_dependencies()
        self._validate_ranges()

    @property
    def direction(self) -> Optional[str]:
        """``maximize`` or ``minimize`` as the configuration states it; None if it does not."""
        value = self.objective.get("type")
        return str(value) if value else None

    @classmethod
    def _valid_objective(cls, objective: Any) -> Dict[str, Any]:
        if objective is None:
            return {}
        if not isinstance(objective, dict):
            raise HyperparamConfigError(
                f"objective must be {{metric: <name>, type: maximize | minimize}}, "
                f"got {objective!r}"
            )
        _reject_unknown(objective, cls.OBJECTIVE_KEYS, "objective")
        out = dict(objective)
        if out.get("type") is not None:
            direction = str(out["type"]).strip().lower()
            if direction not in cls.VALID_DIRECTIONS:
                close = difflib.get_close_matches(direction, cls.VALID_DIRECTIONS, n=1)
                hint = f" — did you mean '{close[0]}'?" if close else ""
                raise HyperparamConfigError(
                    f"objective.type '{out['type']}' is not maximize or minimize{hint}"
                )
            out["type"] = direction
        return out

    def advice(self) -> List[str]:
        """What loads but probably does not do what was meant (warnings, not errors)."""
        out: List[str] = []
        metric = str(self.objective.get("metric") or "")
        if metric.startswith("test_"):
            out.append(
                f"objective.metric '{metric}' is a test metric: a search that picks on the "
                "test set reports a score no unseen data will match. Point it at a "
                "validation metric (val_...)."
            )
        bare = metric.removeprefix("val_")
        if bare.startswith("neg_") and self.direction == "minimize":
            out.append(
                f"objective.metric '{metric}' is negated by scikit-learn (higher is better), "
                "but objective.type is minimize: the search would keep the worst model. "
                "Use type: maximize."
            )
        return out

    #: The keys a range may carry besides ``min`` and ``max``.
    _RANGE_KEYS = frozenset({"min", "max", "step", "log"})

    def _validate_specs(self) -> None:
        """Every search_space entry is a list of values, a ``{min, max}`` range or a
        ``depends_on`` condition.

        Anything else was read as a list of values: a mistyped range such as
        ``{min: 1, maximum: 10}`` searched over its key names ('min', 'maximum'),
        and a string over its letters.
        """
        shapes = "a list of values, a range {min, max[, step, log]}, or {depends_on: …}"
        for name, spec in self.search_space.items():
            if isinstance(spec, (list, tuple)):
                if not spec:
                    raise HyperparamConfigError(f"Param '{name}': the list of values is empty")
                continue
            if not isinstance(spec, dict):
                raise HyperparamConfigError(f"Param '{name}' is {spec!r}: it must be {shapes}")
            if "depends_on" in spec:
                extra = sorted(set(spec) - {"depends_on"})
            elif "min" in spec and "max" in spec:
                extra = sorted(set(spec) - self._RANGE_KEYS)
            else:
                missing = [k for k in ("min", "max") if k not in spec]
                raise HyperparamConfigError(
                    f"Param '{name}' has keys {sorted(spec)}: a range needs "
                    f"{' and '.join(repr(k) for k in missing)}; it must be {shapes}"
                )
            if extra:
                raise HyperparamConfigError(
                    f"Param '{name}': unknown key(s) {extra}; it must be {shapes}"
                )
            if self._is_range_spec(spec):
                low, high = spec["min"], spec["max"]
                if not all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) for v in (low, high)
                ):
                    raise HyperparamConfigError(
                        f"Param '{name}': a range's min and max are numbers, got {low!r}, {high!r}"
                    )
                if low >= high:
                    # It built an empty grid, and the run failed inside the search.
                    raise HyperparamConfigError(
                        f"Param '{name}': min ({low}) must be below max ({high})"
                    )
                step = spec.get("step", 1)
                if isinstance(step, bool) or not isinstance(step, (int, float)) or step <= 0:
                    raise HyperparamConfigError(
                        f"Param '{name}': step must be above 0, got {step!r}"
                    )

    @classmethod
    def from_dict(cls, data: dict) -> "HyperparamConfig":
        """Build from a dict (loaded from YAML or JSON)."""
        if not isinstance(data, dict):
            raise HyperparamConfigError(
                f"a search configuration is a mapping (algorithm, search_space, objective...), "
                f"got {type(data).__name__}"
            )
        _reject_unknown(data, cls.KEYS, "search configuration")
        return cls(
            algorithm=data.get("algorithm", "grid"),
            cv_folds=data.get("cv_folds", 5),
            n_trials=data.get("n_trials"),
            objective=data.get("objective"),
            search_space=data.get("search_space"),
            storage=data.get("storage"),
            pruner=data.get("pruner"),
            study_name=data.get("study_name"),
        )

    @staticmethod
    def _is_conditional(spec: Any) -> bool:
        """Return True if this spec defines a conditional parameter (has ``depends_on``)."""
        return isinstance(spec, dict) and "depends_on" in spec

    def _get_dependency_parents(self) -> set:
        """Return the set of parent param names referenced in conditional specs."""
        parents: set = set()
        for spec in self.search_space.values():
            if self._is_conditional(spec):
                dep = spec["depends_on"]
                if isinstance(dep, dict):
                    parents.add(dep.get("param", ""))
        return parents

    def _get_conditional_params(self) -> List[str]:
        """Return names of params that have ``depends_on``."""
        return [n for n, s in self.search_space.items() if self._is_conditional(s)]

    def _get_unconditional_params(self) -> List[str]:
        """Return names of params without ``depends_on``."""
        return [n for n, s in self.search_space.items() if not self._is_conditional(s)]

    def _validate_ranges(self) -> None:
        """A ``log: true`` range must start above zero: log(0) is undefined, and Optuna
        rejects an integer log range below 1."""
        for name, spec in self.search_space.items():
            if not (self._is_range_spec(spec) and spec.get("log")):
                continue
            whole = self._is_int_range(spec)
            if (spec["min"] < 1) if whole else (spec["min"] <= 0):
                raise HyperparamConfigError(
                    f"Param '{name}': a log range needs 'min' "
                    f"{'>= 1 for whole numbers' if whole else '> 0'} (got {spec['min']!r})"
                )

    def _validate_dependencies(self) -> None:
        """Validate that all dependency references are resolvable."""
        for name, spec in self.search_space.items():
            if not self._is_conditional(spec):
                continue
            dep = spec["depends_on"]
            if not isinstance(dep, dict):
                raise HyperparamConfigError(
                    f"Param '{name}': 'depends_on' must be a dict with 'param' and 'mapping'"
                )
            parent = dep.get("param")
            if not parent:
                raise HyperparamConfigError(f"Param '{name}': 'depends_on.param' is required")
            if parent not in self.search_space:
                raise HyperparamConfigError(
                    f"Param '{name}' depends on '{parent}' which is not in search_space"
                )
            if self._is_conditional(self.search_space[parent]):
                raise HyperparamConfigError(
                    f"Param '{name}' depends on '{parent}' which is itself conditional "
                    f"— only one level of nesting is supported"
                )
            mapping = dep.get("mapping")
            if not isinstance(mapping, dict):
                raise HyperparamConfigError(f"Param '{name}': 'depends_on.mapping' must be a dict")
            parent_values = self._values_for(parent)
            for pv in parent_values:
                if pv not in mapping:
                    raise HyperparamConfigError(
                        f"Param '{name}': missing mapping for parent '{parent}' = {pv!r}"
                    )

    @staticmethod
    def _is_range_spec(v: Any) -> bool:
        return isinstance(v, dict) and "min" in v and "max" in v and "depends_on" not in v

    @classmethod
    def _is_int_range(cls, v: Any) -> bool:
        """A range spec whose grid expansion is whole numbers (see ``_values_for``):
        ``min``, ``max`` and ``step`` all whole. ``{min: 1, max: 1.5}`` is a float range."""
        return cls._is_range_spec(v) and not any(
            isinstance(x, float) for x in (v.get("step", 1), v["min"], v["max"])
        )

    def _values_for(self, name: str) -> list:
        """Return the discrete list of values for a parameter, expanding range specs."""
        spec = self.search_space.get(name)
        if spec is None:
            return []
        if self._is_conditional(spec):
            mapping = spec["depends_on"]["mapping"]
            seen: set = set()
            result = []
            for vals in mapping.values():
                for v in vals:
                    if v not in seen:
                        seen.add(v)
                        result.append(v)
            return result
        if self._is_range_spec(spec):
            step = spec.get("step", 1)
            if not self._is_int_range(spec):
                return self._frange(spec["min"], spec["max"], step)
            return list(range(int(spec["min"]), int(spec["max"]) + 1, int(step)))
        return list(spec)

    def _allowed_values_for(self, name: str, parent_values: Dict[str, Any]) -> list:
        """Return the values allowed for a conditional param given resolved parent values."""
        spec = self.search_space.get(name)
        if not self._is_conditional(spec):
            return self._values_for(name)

        dep = cast(Dict[str, Any], spec)["depends_on"]
        parent = dep["param"]
        pv = parent_values.get(parent)

        mapping = dep["mapping"]
        if pv in mapping:
            return list(mapping[pv])
        return list(mapping.get(None, []))

    @staticmethod
    def _frange(start: float, stop: float, step: float) -> list:
        n = int(math.ceil((stop - start) / step)) if step > 0 else 0
        stop_r = round(stop, 10)
        values = []
        for i in range(n + 1):
            v = round(start + i * step, 10)
            if v <= stop_r:
                values.append(v)
        return values

    def has_conditional_params(self) -> bool:
        """Return True if any parameter has a ``depends_on`` clause."""
        return any(self._is_conditional(s) for s in self.search_space.values())

    # ------------------------------------------------------------------
    # builders
    # ------------------------------------------------------------------
    def build_param_grid(self) -> Union[ParamGrid, List[ParamGrid]]:
        """Build an sklearn-style ``param_grid``."""
        if self.algorithm != "grid":
            logger.warning(
                "build_param_grid() called for algorithm='{}'. "
                "Use build_distributions() for non-grid algorithms.",
                self.algorithm,
            )

        if not self.has_conditional_params():
            return {name: self._values_for(name) for name in self.search_space}

        return self._build_conditional_grids()

    def _build_conditional_grids(self) -> List[ParamGrid]:
        """Build one sub-grid per parent-value combination."""
        unconditional = self._get_unconditional_params()
        conditional = self._get_conditional_params()
        parents = self._get_dependency_parents()

        base_grid: ParamGrid = {n: self._values_for(n) for n in unconditional}

        parent_grid: ParamGrid = {n: self._values_for(n) for n in parents}

        parent_keys = list(parent_grid.keys())
        parent_combos = (
            [
                dict(zip(parent_keys, combo, strict=True))
                for combo in itertools.product(*(parent_grid[k] for k in parent_keys))
            ]
            if parent_keys
            else [{}]
        )

        grids: List[ParamGrid] = []
        for parent_vals in parent_combos:
            sub_grid = dict(base_grid)
            for pname, pval in parent_vals.items():
                sub_grid[pname] = [pval]
            for cname in conditional:
                allowed = self._allowed_values_for(cname, parent_vals)
                sub_grid[cname] = allowed
            grids.append(sub_grid)

        return grids

    def build_distributions(self) -> Distribution:
        """Build a dict suitable for sklearn's ``RandomizedSearchCV``."""
        if self.has_conditional_params():
            logger.warning(
                "build_distributions() called with conditional params (depends_on). "
                "RandomizedSearchCV does not support conditional spaces natively. "
                "Consider using build_param_grid() or Optuna instead."
            )

        dists: Distribution = {}
        needs_scipy = any(self._is_range_spec(s) for s in self.search_space.values())
        if needs_scipy:
            try:
                from scipy.stats import loguniform, uniform  # type: ignore
            except ImportError as exc:
                raise HyperparamConfigError(
                    "Range-spec ('min'/'max') parameters require 'scipy'. "
                    "Install with: pip install scipy"
                ) from exc

        for name, spec in self.search_space.items():
            if self._is_int_range(spec):
                dists[name] = IntegerRange(
                    spec["min"], spec["max"], int(spec.get("step", 1)), bool(spec.get("log"))
                )
            elif self._is_range_spec(spec):
                if spec.get("log", False):
                    dists[name] = loguniform(spec["min"], spec["max"])
                else:
                    dists[name] = uniform(spec["min"], spec["max"] - spec["min"])
            else:
                dists[name] = self._values_for(name)
        return dists

    def suggest_params(self, trial: Any) -> Dict[str, Any]:
        """Sample a set of parameters from an Optuna trial."""
        params: Dict[str, Any] = {}

        if not self.has_conditional_params():
            # Fast path — no dependencies, any order is fine
            for name, spec in self.search_space.items():
                params[name] = self._suggest_one(trial, name, spec)
            return params

        parents = self._get_dependency_parents()
        conditional = self._get_conditional_params()

        for name in self._get_unconditional_params():
            if name not in parents:
                params[name] = self._suggest_one(trial, name, self.search_space[name])

        for name in parents:
            params[name] = self._suggest_one(trial, name, self.search_space[name])

        for name in conditional:
            allowed = self._allowed_values_for(name, params)
            # Optuna fixes the choices of a name for the whole study, and the choices
            # here depend on the parent's value: suggest under one name per parent value.
            parent = self.search_space[name]["depends_on"]["param"]
            params[name] = trial.suggest_categorical(
                f"{name}__{parent}={params[parent]!r}", allowed
            )

        return params

    def _suggest_one(self, trial: Any, name: str, spec: Any) -> Any:
        """Suggest a single parameter value from an Optuna trial."""
        if self._is_int_range(spec):
            if spec.get("log", False):
                return trial.suggest_int(name, int(spec["min"]), int(spec["max"]), log=True)
            return trial.suggest_int(
                name, int(spec["min"]), int(spec["max"]), step=int(spec.get("step", 1))
            )
        if self._is_range_spec(spec):
            if spec.get("log", False):
                return trial.suggest_float(name, spec["min"], spec["max"], log=True)
            return trial.suggest_float(name, spec["min"], spec["max"])

        return trial.suggest_categorical(name, list(spec))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "algorithm": self.algorithm,
            "cv_folds": self.cv_folds,
            "n_trials": self.n_trials,
            "objective": dict(self.objective),
            "search_space": dict(self.search_space),
        }


def search_config_json_schema() -> Dict[str, Any]:
    """JSON Schema of one entry of a search file (``hyperparams.yaml``), for the editor.

    Built from the keys ``HyperparamConfig`` accepts, so the two cannot drift apart.
    """
    number = {"type": "number"}
    range_spec = {
        "type": "object",
        "description": "A range: whole numbers when min, max and step are whole",
        "required": ["min", "max"],
        "additionalProperties": False,
        "properties": {
            "min": number,
            "max": number,
            "step": {"type": "number", "exclusiveMinimum": 0},
            "log": {"type": "boolean", "description": "Sample on a log scale (min > 0)"},
        },
    }
    conditional = {
        "type": "object",
        "description": "Searched only with its parent's value (one level)",
        "required": ["depends_on"],
        "additionalProperties": False,
        "properties": {
            "depends_on": {
                "type": "object",
                "required": ["param", "mapping"],
                "additionalProperties": False,
                "properties": {
                    "param": {"type": "string"},
                    "mapping": {
                        "type": "object",
                        "description": "Parent value -> the values of this parameter",
                        "additionalProperties": {"type": "array", "minItems": 1},
                    },
                },
            }
        },
    }
    entry: Dict[str, Any] = {
        "type": "object",
        "description": "A search: name it in the pipeline with hyperparams_config",
        "additionalProperties": False,
        "properties": {
            "algorithm": {"enum": list(HyperparamConfig.VALID_ALGORITHMS), "default": "grid"},
            "n_trials": {
                "type": "integer",
                "minimum": 1,
                "description": "Default: grid 1, random 30, bayesian 50",
            },
            "cv_folds": {"type": "integer", "minimum": 2, "default": 5},
            "objective": {
                "type": "object",
                "required": ["metric", "type"],
                "additionalProperties": False,
                "properties": {
                    "metric": {
                        "type": "string",
                        "description": "A validation metric the training node logs (val_...)",
                    },
                    "type": {"enum": list(HyperparamConfig.VALID_DIRECTIONS)},
                },
            },
            "search_space": {
                "type": "object",
                "description": "Parameter -> a list of values, a range or a condition",
                "additionalProperties": {
                    "anyOf": [{"type": "array", "minItems": 1}, range_spec, conditional]
                },
            },
            "storage": {"type": "string", "description": "bayesian: Optuna storage URL"},
            "pruner": {"enum": list(HyperparamConfig.VALID_PRUNERS)},
            "study_name": {"type": "string", "description": "bayesian: resumed from storage"},
        },
    }
    assert set(entry["properties"]) == set(HyperparamConfig.KEYS)
    return {
        "type": "object",
        "description": "hyperparams.yaml: one search per key; a pipeline names its key "
        "with hyperparams_config",
        "additionalProperties": entry,
    }


def _whole_number(key: str, value: Any, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise HyperparamConfigError(f"{key} must be a whole number >= {minimum}, got {value!r}")
    return int(value)


def _reject_unknown(values: Dict[str, Any], known: Sequence[str], where: str) -> None:
    for key in values:
        if key in known:
            continue
        close = difflib.get_close_matches(str(key), list(known), n=1, cutoff=0.6)
        hint = f" — did you mean '{close[0]}'?" if close else ""
        raise HyperparamConfigError(
            f"unknown {where} key '{key}'{hint} (one of: {', '.join(known)})"
        )


class SweepLimitError(ValueError):
    """Raised when a sweep spec expands beyond the maximum number of runs."""


def expand_sweep_grid(
    params: Dict[str, Any],
    max_runs: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Expand a flat config into a cartesian product of hyperparameter combos."""
    cleaned = dict(params)
    max_runs = int(cleaned.pop("max_runs", max_runs or 50))

    swept = {k: v for k, v in cleaned.items() if isinstance(v, list)}
    fixed = {k: v for k, v in cleaned.items() if not isinstance(v, list)}
    if not swept:
        return [dict(fixed)]

    total = 1
    for key, values in swept.items():
        if not values:
            raise SweepLimitError(f"Swept key '{key}' has an empty list")
        total *= len(values)
    if total > max_runs:
        raise SweepLimitError(
            f"Sweep expands to {total} runs, above the limit of {max_runs}. "
            f"Reduce the grid or set 'max_runs: {total}' explicitly."
        )

    keys = list(swept.keys())
    combos = []
    for combo_values in itertools.product(*(swept[k] for k in keys)):
        combo = dict(fixed)
        combo.update(dict(zip(keys, combo_values, strict=True)))
        combos.append(combo)
    return combos


def load_hyperparams_config(
    source: Union[str, Path, Dict[str, Any]],
    pipeline_key: Optional[str] = None,
    required: bool = True,
) -> Optional["HyperparamConfig"]:
    """Load a hyperparameter configuration from a YAML file or dict.

    A file with several top-level keys needs ``pipeline_key``. With ``required=False`` a
    missing key is not an error: the caller was only asking whether the file applies to a
    pipeline that never named a key, and for one that does not search the answer is no.
    """
    if isinstance(source, dict):
        data = source
    else:
        import yaml  # type: ignore

        p = Path(source)
        if not p.exists():
            logger.warning("Hyperparams file not found: {}", p)
            return None
        with p.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

    if not data:
        return None

    if pipeline_key is None:
        if len(data) == 1:
            pipeline_key = next(iter(data))
        elif required:
            logger.error(
                "pipeline_key is required when the hyperparams file has {} top-level keys",
                len(data),
            )
            return None
        else:
            logger.debug(
                "Hyperparams file has {} top-level keys and this pipeline names none: "
                "no search is configured for it",
                len(data),
            )
            return None

    entry = data.get(pipeline_key)
    if entry is None:
        logger.warning("Key '{}' not found in hyperparams config", pipeline_key)
        return None

    return HyperparamConfig.from_dict(entry)
