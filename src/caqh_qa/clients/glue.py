from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from caqh_qa.clients.aws import client
from caqh_qa.wait import wait_until

TERMINAL = {"SUCCEEDED", "FAILED", "STOPPED", "TIMEOUT", "ERROR"}


@dataclass(frozen=True)
class GlueRun:
    job_name: str
    run_id: str
    state: str
    log_stream: str
    execution_seconds: int
    error_message: str | None
    started_on: Any
    completed_on: Any

    @property
    def succeeded(self) -> bool:
        return self.state == "SUCCEEDED"


class GlueClient:
    def __init__(self) -> None:
        from config.settings import load_settings

        self._glue = client("glue")
        self._cfg = load_settings().glue

    def start(self, job_name: str, arguments: dict[str, str] | None = None) -> str:
        payload: dict[str, Any] = {"JobName": job_name}
        if arguments:
            payload["Arguments"] = arguments
        return self._glue.start_job_run(**payload)["JobRunId"]  # type: ignore[attr-defined]

    def get(self, job_name: str, run_id: str) -> dict[str, Any]:
        return self._glue.get_job_run(  # type: ignore[attr-defined]
            JobName=job_name, RunId=run_id, PredecessorsIncluded=False
        )["JobRun"]

    def wait_for(self, job_name: str, run_id: str, timeout: int | None = None) -> GlueRun:
        run = wait_until(
            lambda: (r := self.get(job_name, run_id)) if r["JobRunState"] in TERMINAL else None,
            timeout=timeout or self._cfg.timeout_s,
            interval=self._cfg.poll_interval_s,
            desc=f"glue run {job_name}/{run_id} to reach a terminal state",
        )
        return GlueRun(
            job_name=job_name,
            run_id=run_id,
            state=run["JobRunState"],
            # LOG-06: JobUID in the log body is a hardcoded literal. The log
            # STREAM name (== run id) is the only reliable per-run correlator.
            log_stream=run.get("Id", run_id),
            execution_seconds=int(run.get("ExecutionTime", 0)),
            error_message=run.get("ErrorMessage"),
            started_on=run.get("StartedOn"),
            completed_on=run.get("CompletedOn"),
        )

    def run_and_wait(
        self,
        job_name: str,
        arguments: dict[str, str] | None = None,
        timeout: int | None = None,
        *,
        require_success: bool = True,
    ) -> GlueRun:
        run = self.wait_for(job_name, self.start(job_name, arguments), timeout)
        if require_success and not run.succeeded:
            # LOG-10: '[COMPLETE] ...' is logged before cleanup, so log text is
            # never the success oracle -- JobRunState is.
            raise AssertionError(
                f"{job_name} ended {run.state} after {run.execution_seconds}s: "
                f"{run.error_message} (log stream {run.log_stream})"
            )
        return run