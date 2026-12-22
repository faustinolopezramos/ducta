"""`ducta certify show` names the models a run used (UX/DX review 2026-12-17).

The ml-scoring template says "which model scored them: the certificate names the
exact version", but `show` printed the node as type "batch" and no model at all;
only --json had it.
"""

from __future__ import annotations

from ducta.console.commands.certify_cmds import _model_rows

SERVING = {
    "name": "score",
    "type": "batch",
    "ml": {
        "stage": "serving",
        "model": {
            "name": "churn-model",
            "version": 3,
            "stage_at_resolution": "production",
            "artifact_sha256": "sha256:5a0678de82dce7bbcde3",
        },
    },
}
TRAINING = {
    "name": "train",
    "type": "batch",
    "ml": {
        "stage": "training",
        "registered": [
            {
                "name": "churn-model",
                "version": 4,
                "promoted_to": "Production",
                "sha256": "sha256:abc",
            }
        ],
    },
}


def test_the_served_model_and_its_version():
    assert _model_rows([SERVING]) == [
        ["score", "scored with", "churn-model", "v3", "production", "5a0678de82dc"]
    ]


def test_a_registered_model_and_where_it_was_promoted():
    assert _model_rows([TRAINING]) == [
        ["train", "registered", "churn-model", "v4", "→ Production", "abc"]
    ]


def test_a_node_without_a_model_has_no_row():
    assert _model_rows([{"name": "etl", "type": "batch"}]) == []
