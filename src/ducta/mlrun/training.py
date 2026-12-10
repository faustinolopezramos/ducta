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

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

from loguru import logger

from ducta.mlrun.baseline import compare_to_baseline, trivial_baseline_metrics
from ducta.mlrun.persistence import _ctx_get, log_run_metrics, log_run_params, persist_model
from ducta.mlrun.search import validation_metric_name
from ducta.mlrun.split import split_dataframe, tag_partitions

_TARGET = "__ducta_target__"
_FALLBACK_SEED = 42
_FALLBACK_SPLIT = {"method": "random", "test_size": 0.2}
_FALLBACK_CV_FOLDS = 5
_TASKS = ("classification", "regression")


@dataclass
class TrainResult:
    """What :func:`train_with_search` produced."""

    model: Any
    best_params: Dict[str, Any]
    cv_score: Optional[float]
    metrics: Dict[str, float]
    X_train: Any
    X_test: Any
    y_train: Any
    y_test: Any
    X_val: Any = None
    y_val: Any = None
    persisted: Optional[Dict[str, Any]] = field(default=None)

    def partition_frame(self, frame: Any, column: str = "split") -> Any:
        """``frame`` with a column saying which rows trained the model and which did not.

        ``frame`` must share the index of the ``X`` that was passed in (e.g. the DataFrame
        it was cut from, with predictions added).
        """
        parts = [self.X_train] + ([self.X_val] if self.X_val is not None else []) + [self.X_test]
        return tag_partitions(frame, *parts, column=column)

    def metrics_frame(self) -> Any:
        """The metrics as a one-row pandas DataFrame, the usual return value of a node."""
        import pandas as pd

        return pd.DataFrame([self.metrics])


def _plain(value: Any) -> Any:
    """numpy scalars to Python ones: the model registry rejects the former."""
    return value.item() if hasattr(value, "item") and getattr(value, "ndim", 1) == 0 else value


def _numeric(metrics: Mapping[str, Any]) -> Dict[str, float]:
    return {k: float(v) for k, v in metrics.items() if isinstance(v, (int, float))}


def _evaluate(model: Any, X_test: Any, y_test: Any, task: str) -> Dict[str, float]:
    from sklearn import metrics as skm

    predicted = model.predict(X_test)
    if task == "regression":
        import numpy as np

        return {
            "rmse": float(np.sqrt(skm.mean_squared_error(y_test, predicted))),
            "mae": float(skm.mean_absolute_error(y_test, predicted)),
            "r2": float(skm.r2_score(y_test, predicted)),
        }

    classes = sorted(set(y_test))
    average = "binary" if len(classes) <= 2 else "macro"
    # "binary" scores the label ``pos_label`` (1 by default), which a target of
    # 'yes'/'no', {0, 2} or {-1, 1}-without-a-1 does not have: the greater label is the
    # positive class, as it is for roc_auc_score and predict_proba's second column.
    options: Dict[str, Any] = {"average": average, "zero_division": 0}
    if average == "binary":
        options["pos_label"] = classes[-1]
    out = {
        "accuracy": float(skm.accuracy_score(y_test, predicted)),
        "f1": float(skm.f1_score(y_test, predicted, **options)),
        "precision": float(skm.precision_score(y_test, predicted, **options)),
        "recall": float(skm.recall_score(y_test, predicted, **options)),
    }
    if hasattr(model, "predict_proba") and len(classes) == 2:
        out["auc"] = float(skm.roc_auc_score(y_test, model.predict_proba(X_test)[:, 1]))
    return out


#: A metric's short name (what ``_evaluate`` and the baseline report) for each way a
#: data scientist may write it.
_METRIC_ALIASES = {
    "auc": "auc",
    "auc_roc": "auc",
    "roc_auc": "auc",
    "neg_root_mean_squared_error": "rmse",
    "neg_mean_absolute_error": "mae",
    "neg_mean_squared_error": "mse",
    "f1_macro": "f1",
    "precision_macro": "precision",
    "recall_macro": "recall",
}

#: The sklearn scorer of each short name, by task (multiclass averages macro).
_SKLEARN_SCORERS = {
    "auc": "roc_auc",
    "accuracy": "accuracy",
    "f1": "f1",
    "precision": "precision",
    "recall": "recall",
    "rmse": "neg_root_mean_squared_error",
    "mae": "neg_mean_absolute_error",
    "mse": "neg_mean_squared_error",
    "r2": "r2",
}


def short_metric(metric: str) -> str:
    """``val_auc``, ``test_auc``, ``roc_auc`` and ``auc_roc`` are all ``auc``."""
    name = metric.strip()
    for prefix in ("val_", "test_"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
            break
    return _METRIC_ALIASES.get(name, name)


def _objective_value(
    objective: str, metrics: Dict[str, Any], cv_score: Optional[float], scoring: Optional[str]
) -> Optional[float]:
    """The score ``--search`` ranks a trial on, in the sign the objective is written in.

    The held-out ``val_<metric>`` when the split has one, else the cross-validated
    score. sklearn negates error scores (``neg_root_mean_squared_error``) and the
    held-out metrics are positive (``val_rmse``), so both are taken to the plain
    value first: ``rmse`` + minimize and ``neg_root_mean_squared_error`` + maximize
    then pick the same trial, whichever split there is.
    """
    held_out = metrics.get(f"val_{short_metric(objective)}")
    plain: Optional[float] = float(held_out) if held_out is not None else None
    if plain is None and cv_score is not None:
        plain = -cv_score if str(scoring or "").startswith("neg_") else cv_score
    if plain is None:
        return None
    bare = objective[len("val_") :] if objective.startswith("val_") else objective
    return -plain if bare.startswith("neg_") else plain


def sklearn_scoring(metric: str, *, multiclass: bool = False) -> str:
    """The sklearn scorer for *metric* as the pipeline names it (``val_auc`` → ``roc_auc``).

    A name sklearn already knows passes unchanged; any other is a ConfigurationError
    that lists what works, instead of sklearn's list of every scorer.
    """
    from sklearn.metrics import get_scorer_names

    from ducta.core.errors import ConfigurationError

    binary_only = ("f1", "precision", "recall", "roc_auc")
    if metric in get_scorer_names() and not (multiclass and metric in binary_only):
        return metric
    short = short_metric(metric)
    scorer = _SKLEARN_SCORERS.get(short)
    if scorer is None:
        raise ConfigurationError(
            f"The search objective '{metric}' is not a metric train_with_search can "
            f"score: use one of {', '.join(sorted(_SKLEARN_SCORERS))} (val_auc, "
            "val_f1, …) or an sklearn scorer name."
        )
    if multiclass and scorer in ("f1", "precision", "recall"):
        return f"{scorer}_macro"
    if multiclass and scorer == "roc_auc":
        return "roc_auc_ovr"
    return scorer


def _partition_metrics(model: Any, X: Any, y: Any, task: str, prefix: str) -> Dict[str, float]:
    """The model's metrics on one partition, as ``<prefix>_<metric>``."""
    return {f"{prefix}_{k}": v for k, v in _evaluate(model, X, y, task).items()}


def _pin(space: Any, pinned: Mapping[str, Any]) -> Any:
    """``space`` (a grid, or the sub-grids of conditional parameters, or distributions)
    with every pinned parameter reduced to its one given value."""
    if isinstance(space, list):
        return [_pin(sub, pinned) for sub in space]
    return {name: ([pinned[name]] if name in pinned else values) for name, values in space.items()}


def _plan_search(hp_cfg, param_grid, pinned: Mapping[str, Any]) -> Tuple[Any, Any]:
    """The ``(param_grid, distributions)`` this run searches, with pinned values fixed.

    A value the run was explicitly given (``--hyperparams``, a ``--sweep`` or ``--search``
    trial) is not searched: the search inside the node covers only the rest. When the run
    pins every parameter of the search space, that is a search of one point: it still
    cross-validates it, so the run reports the score a search over it would.
    """
    if param_grid is not None:
        return _pin(param_grid, pinned), None
    if hp_cfg is None or not hp_cfg.search_space:
        return None, None
    if set(hp_cfg.search_space) <= set(pinned):
        # Not built from the config: a bayesian space may hold ranges, not a grid.
        return {name: [pinned[name]] for name in hp_cfg.search_space}, None
    algorithm = hp_cfg.algorithm
    if algorithm == "grid":
        return _pin(hp_cfg.build_param_grid(), pinned), None
    if algorithm == "random":
        return None, _pin(hp_cfg.build_distributions(), pinned)
    return None, None  # bayesian with free parameters: _build_searcher says what to do


def _build_searcher(estimator, param_grid, distributions, hp_cfg, scoring, cv, seed, task) -> Any:
    from sklearn.model_selection import GridSearchCV, KFold, RandomizedSearchCV, StratifiedKFold

    folds = (StratifiedKFold if task == "classification" else KFold)(
        n_splits=cv, shuffle=True, random_state=seed
    )
    if param_grid is None and distributions is None:
        raise ValueError(
            "train_with_search runs grid and random searches inside the node; a 'bayesian' "
            "search drives whole runs, so use `ducta start --search` for it. (Under "
            "`--search` every parameter of the search space is fixed by the trial, so this "
            "message means some are not: check that the space and the search agree.)"
        )
    if distributions is not None:
        return RandomizedSearchCV(
            estimator,
            param_distributions=distributions,
            n_iter=hp_cfg.n_trials,
            scoring=scoring,
            cv=folds,
            n_jobs=-1,
            random_state=seed,
        )
    return GridSearchCV(estimator, param_grid=param_grid, scoring=scoring, cv=folds, n_jobs=-1)


def _baseline_gate(
    metrics: Dict[str, float],
    baseline_metric: str,
    y: Any,
    partition: str,
    task: str,
    *,
    higher_is_better: Optional[bool],
    min_delta: float,
    extra_baselines: Optional[Dict[str, float]],
) -> Dict[str, float]:
    """The trivial predictor's metrics on *partition*; raises if the model does not beat it.

    A ``baseline_metric`` the model was not scored on is a configuration error, said as
    one — not "the model does not beat the baseline".
    """
    from ducta.core.errors import ConfigurationError

    short = short_metric(baseline_metric)
    key = f"{partition}_{short}"
    if key not in metrics:
        available = sorted(
            k[len(partition) + 1 :] for k in metrics if k.startswith(f"{partition}_")
        )
        raise ConfigurationError(
            f"baseline_metric '{baseline_metric}' is not one of the metrics the model is "
            f"scored on: {', '.join(available)}"
        )
    baseline = trivial_baseline_metrics(y, task=task)
    baseline.update(extra_baselines or {})
    better_up = (
        higher_is_better if higher_is_better is not None else short not in ("mae", "rmse", "mse")
    )
    passes, message = compare_to_baseline(
        {short: metrics[key]}, baseline, short, min_delta=min_delta, higher_is_better=better_up
    )
    logger.info("Baseline gate ({} on {}): {}", short, partition, message)
    if not passes:
        raise ValueError(
            f"Baseline gate FAILED — model does not beat the trivial baseline: {message}"
        )
    return baseline


def _log_metrics(ml_context: Any, metrics: Mapping[str, float]) -> None:
    """Best-effort: record each metric on the run, if this run is tracked."""
    log_run_metrics(ml_context, metrics)


def train_with_search(
    estimator: Any,
    X: Any,
    y: Any,
    ml_context: Any = None,
    *,
    task: str,
    scoring: Optional[str] = None,
    param_grid: Optional[Dict[str, Any]] = None,
    fit_params: Optional[Dict[str, Any]] = None,
    baseline_metric: Optional[str] = None,
    higher_is_better: Optional[bool] = None,
    min_delta: float = 0.0,
    extra_baselines: Optional[Dict[str, float]] = None,
    name: Optional[str] = None,
    framework: str = "sklearn",
    native: bool = False,
    promote: Optional[str] = None,
) -> TrainResult:
    """Split, search, evaluate, gate, track and (with ``name``) register one model.

    ``promote="production"`` then promotes it through the project's
    ``settings.mlops.promotion_policy`` (see :func:`persist_model`).
    """
    if task not in _TASKS:
        raise ValueError(f"task must be one of {_TASKS}, got {task!r}")
    import pandas as pd

    hp_cfg = _ctx_get(ml_context, "hyperparams_config")
    seed = _ctx_get(ml_context, "node_seed") or _ctx_get(ml_context, "seed") or _FALLBACK_SEED
    cv = int(
        _ctx_get(ml_context, "cv_folds") or getattr(hp_cfg, "cv_folds", None) or _FALLBACK_CV_FOLDS
    )

    # ── split: the one the pipeline file declares ──────────────────────────────
    target = getattr(y, "name", None) or "target"
    if target in X.columns:
        raise ValueError(f"The target column '{target}' is also in X; drop it from the features")
    target_series = pd.Series(list(y), index=X.index, name=target) if not hasattr(y, "index") else y
    data = X.copy()
    data[target] = target_series.to_numpy()
    split = _ctx_get(ml_context, "split")
    if split is None and ml_context is None:
        split = _FALLBACK_SPLIT  # outside a Ducta run
    parts = split_dataframe(data, split, default_seed=seed, ml_context=ml_context)
    train_df, test_df = parts[0], parts[-1]
    val_df = parts[1] if len(parts) == 3 else None
    X_train, y_train = train_df.drop(columns=[target]), train_df[target]
    X_test, y_test = test_df.drop(columns=[target]), test_df[target]

    # ── search ─────────────────────────────────────────────────────────────────
    if isinstance(estimator, type):
        try:
            estimator = estimator(random_state=seed)
        except TypeError:
            estimator = estimator()
    objective = getattr(hp_cfg, "objective", None) or {}
    objective_metric = scoring or objective.get("metric") or None
    multiclass = task == "classification" and y_train.nunique() > 2
    scoring = sklearn_scoring(objective_metric, multiclass=multiclass) if objective_metric else None
    accepted = estimator.get_params() if hasattr(estimator, "get_params") else {}
    pinned = {
        k: v for k, v in (_ctx_get(ml_context, "cli_hyperparams") or {}).items() if k in accepted
    }
    param_grid, distributions = _plan_search(hp_cfg, param_grid, pinned)
    bayesian_free = hp_cfg is not None and hp_cfg.search_space and hp_cfg.algorithm == "bayesian"
    if param_grid is not None or distributions is not None or bayesian_free:
        if pinned:
            estimator.set_params(**pinned)
        searcher = _build_searcher(
            estimator, param_grid, distributions, hp_cfg, scoring, cv, seed, task
        )
        searcher.fit(X_train, y_train, **(fit_params or {}))
        model = searcher.best_estimator_
        # What the model really is: the search's winner, and the values it was given.
        best_params = {**{k: _plain(v) for k, v in pinned.items()}, **dict(searcher.best_params_)}
        cv_score = float(searcher.best_score_)
        logger.info("Best params: {} (CV {}={:.4f})", best_params, scoring or "score", cv_score)
    else:
        fixed = _ctx_get(ml_context, "hyperparams") or {}
        if fixed and accepted:
            estimator.set_params(**{k: v for k, v in fixed.items() if k in accepted})
        model = estimator.fit(X_train, y_train, **(fit_params or {}))
        best_params = {k: _plain(v) for k, v in fixed.items()}
        cv_score = None

    # The values the model really has, on the run as well as on the model it registers:
    # a run table or `ducta experiment compare` reads hyperparameters from the run.
    log_run_params(ml_context, {k: _plain(v) for k, v in best_params.items()})

    # ── evaluate, gate, track, register ────────────────────────────────────────
    # Named as a hand-written node names them: val_* on the validation partition the
    # pipeline declared (model selection), test_* on the test one (scored once).
    X_val = val_df.drop(columns=[target]) if val_df is not None else None
    y_val = val_df[target] if val_df is not None else None
    metrics = _partition_metrics(model, X_test, y_test, task, "test")
    if X_val is not None:
        metrics.update(_partition_metrics(model, X_val, y_val, task, "val"))
    if cv_score is not None:
        metrics["best_cv_score"] = cv_score
    if objective_metric:
        # What --search ranks trials on: the held-out validation score when the split
        # has one, else the cross-validated one; never a test metric.
        objective_value = _objective_value(str(objective_metric), metrics, cv_score, scoring)
        if objective_value is not None:
            metrics[validation_metric_name(str(objective_metric))] = objective_value

    if baseline_metric:
        metrics.update(
            _baseline_gate(
                metrics,
                baseline_metric,
                y_val if y_val is not None else y_test,
                "val" if y_val is not None else "test",
                task,
                higher_is_better=higher_is_better,
                min_delta=min_delta,
                extra_baselines=extra_baselines,
            )
        )

    _log_metrics(ml_context, _numeric(metrics))

    persisted = None
    if name:
        persisted = persist_model(
            model,
            ml_context,
            name,
            framework=framework,
            metrics=_numeric(metrics),
            hyperparameters={k: _plain(v) for k, v in best_params.items()},
            X=X_train,
            y=y_train,
            native=native,
            log_to_run=False,  # logged just above
            promote=promote,
        )

    return TrainResult(
        model=model,
        best_params=best_params,
        cv_score=cv_score,
        metrics=metrics,
        X_train=X_train,
        X_test=X_test,
        y_train=y_train,
        y_test=y_test,
        X_val=X_val,
        y_val=y_val,
        persisted=persisted,
    )
