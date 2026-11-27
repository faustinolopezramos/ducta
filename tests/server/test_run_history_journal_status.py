"""A stream's status in run history comes from its journal.

UX review 2026-11-16: the history must agree with itself.

* Runs started from the CLI have a certificate and no server record: Runs and
  Certificates showed nothing while Health (reading certificates) showed them.
* A run a previous server left queued or running stayed "pending" forever.
* The stream page read "running" from the journal of a run that was over.
* With authentication off, the web app still asked for credentials.
"""

from __future__ import annotations

from ducta_server.models.execution import (
    StreamingPipelineStatus,
    StreamingStatusResponse,
)
from tests.server.run_history_support import (
    _fresh_cache,  # noqa: F401 — pytest fixtures, used by name
)


class TestJournalStatus:
    def _status(self, pipeline_status):
        return StreamingStatusResponse(
            execution_id="e",
            active=False,
            pipelines=[StreamingPipelineStatus(stream_execution_id="s", status=pipeline_status)],
        )

    def test_a_finished_run_whose_journal_says_running_is_interrupted(self):
        from ducta_server.services.streaming_status import settle_interrupted

        settled = settle_interrupted(self._status("running"), run_finished=True)

        assert settled.pipelines[0].status == "interrupted"

    def test_a_run_still_going_is_left_alone(self):
        from ducta_server.services.streaming_status import settle_interrupted

        settled = settle_interrupted(self._status("running"), run_finished=False)

        assert settled.pipelines[0].status == "running"

    def test_a_journal_that_recorded_its_end_is_left_alone(self):
        from ducta_server.services.streaming_status import settle_interrupted

        settled = settle_interrupted(self._status("stopped"), run_finished=True)

        assert settled.pipelines[0].status == "stopped"
