"""Compatibility facade for the conductor pipeline.

The implementation is split into cohesive modules:

* ``job_queue`` — job creation/cancellation, atomic enqueue and discovery queueing
* ``scheduler`` — APScheduler setup, dispatch loop, processing pause/resume,
  failure-streak state, startup recovery and job-history retention
* ``handlers`` — discover/process job completion and failure handlers

Existing callers import from ``pipeline``; attribute reads and writes are
forwarded to the owning module so module-level monkeypatching keeps working.
"""

import logging
import sys
import types

import db
import handlers
import job_queue
import pipeline_settings as settings
import scheduler

logger = logging.getLogger(__name__)

_EXPORTS = {
    # job_queue
    "_create_job": job_queue,
    "cancel_process_job": job_queue,
    "cancel_jobs_for_source": job_queue,
    "cancel_jobs_for_podcast": job_queue,
    "_enqueue_process_jobs": job_queue,
    "sync_process_jobs": job_queue,
    "queue_episodes_for_processing": job_queue,
    "run_discovery": job_queue,
    "preview_source_change": job_queue,
    # scheduler / dispatch / run state
    "_scheduler": scheduler,
    "_dispatch_wakeup": scheduler,
    "_dispatch_task": scheduler,
    "_consecutive_failures": scheduler,
    "_AUTO_PAUSE_FAILURE_THRESHOLD": scheduler,
    "_CONSECUTIVE_FAILURES_KEY": scheduler,
    "_processing_paused": scheduler,
    "_SWEEP_INTERVAL_SECONDS": scheduler,
    "DEFAULT_DISCOVERY_CRON": scheduler,
    "_SCHEDULER_TIMEZONE": scheduler,
    "wakeup_worker": scheduler,
    "_persist_consecutive_failures": scheduler,
    "_check_consecutive_failure": scheduler,
    "dispatch_worker": scheduler,
    "start_dispatch_worker": scheduler,
    "stop_dispatch_worker": scheduler,
    "get_dispatch_status": scheduler,
    "recover_interrupted_downloads": scheduler,
    "reclaim_stuck_jobs": scheduler,
    "_persist_processing_paused": scheduler,
    "_record_job_run": scheduler,
    "scheduled_discovery": scheduler,
    "purge_job_history": scheduler,
    "_discovery_trigger": scheduler,
    "reschedule_discovery": scheduler,
    "start_scheduler": scheduler,
    "_scheduler_pending_futures": scheduler,
    "_SchedulerShutdownAwaitable": scheduler,
    "stop_scheduler": scheduler,
    "shutdown_scheduler": scheduler,
    "is_processing_paused": scheduler,
    "get_scheduler_status": scheduler,
    "pause_processing": scheduler,
    "resume_processing": scheduler,
    # handlers
    "_summarize_dry_run": handlers,
    "handle_discover_complete": handlers,
    "handle_discover_fail": handlers,
    "handle_process_complete": handlers,
    "_PROCESS_ERROR_OUTCOME": handlers,
    "handle_process_fail": handlers,
}


# Populate the module dict with the initial exported values so introspection and
# tools such as monkeypatch that inspect __dict__ directly see every name; the
# facade class below still resolves reads dynamically from the owning module.
globals().update({name: getattr(owner, name) for name, owner in _EXPORTS.items()})


def __getattr__(name: str):
    owner = _EXPORTS.get(name)
    if owner is not None:
        return getattr(owner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


class _PipelineFacade(types.ModuleType):
    def __getattribute__(self, name: str):
        exports = types.ModuleType.__getattribute__(self, "__dict__").get("_EXPORTS")
        if exports is not None and name in exports:
            return getattr(exports[name], name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name: str, value) -> None:
        exports = self.__dict__.get("_EXPORTS")
        if exports is not None and name in exports:
            setattr(exports[name], name, value)
            self.__dict__[name] = value
            return
        types.ModuleType.__setattr__(self, name, value)


sys.modules[__name__].__class__ = _PipelineFacade
