"""``start --search -q`` printed nothing, not even the best trial (review 2026-12-09).

``start -q`` keeps one line saying the run did its work; a search keeps one too.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.console.commands.execution_cmds import ExecutionCommands
from ducta.core.sweep import SearchOutcome, TrialOutcome


def _commands(monkeypatch, quiet: bool) -> ExecutionCommands:
    import ducta.core.sweep as sweep
    import ducta.mlrun.search as search

    outcome = SearchOutcome(
        search_id="search-x",
        metric="auc",
        direction="maximize",
        trials=[
            TrialOutcome(index=1, params={"depth": 3}, score=0.81),
            TrialOutcome(index=2, params={"depth": 5}, score=0.9058),
        ],
        best_params={"depth": 5},
        best_score=0.9058,
    )
    monkeypatch.setattr(search, "resolve_objective", lambda hp: ("auc", "maximize"))
    monkeypatch.setattr(
        search, "build_search_strategy", lambda *a, **k: SimpleNamespace(n_trials=2)
    )
    monkeypatch.setattr(sweep, "new_search_id", lambda: "search-x")
    monkeypatch.setattr(sweep, "run_search", lambda *a, **k: outcome)

    commands = ExecutionCommands.__new__(ExecutionCommands)
    commands.config = SimpleNamespace(
        quiet=quiet, pipeline="train", search_metric=None, search_trials=2, sweep_parallel=1
    )
    commands._resolve_hyperparams_config = lambda exec_obj: SimpleNamespace(
        study_name=None, algorithm="random"
    )
    commands._resolve_seed = lambda exec_obj: 1
    commands._warn_if_sweep_without_validation_split = lambda exec_obj: None
    commands._make_trial_runner = lambda *a: None
    return commands


@pytest.mark.parametrize("quiet", [True, False])
def test_a_quiet_search_keeps_one_line(monkeypatch, capsys, quiet):
    commands = _commands(monkeypatch, quiet)
    assert commands._execute_search(object(), {}) == 0
    err = capsys.readouterr().err
    line = "✓ search search-x · best auc=0.905800 · 2/2 trial(s) scored"
    assert (line in err) is quiet
