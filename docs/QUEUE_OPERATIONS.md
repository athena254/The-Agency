# Agency queue operations

Set the same environment on the API and Butler processes sharing a task database.

* `AGENCY_TASKS_RECOVER=1` enables recovery of expired task leases at startup and during polling. The poller checks every third of a lease, at most 30 seconds apart plus polling delay. Leave recovery off for handlers that cannot safely replay interrupted work. A lease protects the task row. It cannot undo an external side effect.
* `AGENCY_TASKS_FORGE=1` enables direct dispatch for Forge-domain tasks. Set `AGENCY_TASKS_FORGE_DB` to an absolute database file path with an existing parent and `AGENCY_TASKS_FORGE_REPO` to an existing absolute repository directory. Use a trusted queue and repository. This setting is independent of Butler draft approval. Leave it unset when only draft submission is intended.
* A completed Forge task can still require human approval. Check `output.approval_required`, `state`, `job_id` and `report_id` before shipping. A stale linked worker becomes uncertain on replay and requires investigation. Inspect the existing job before resubmission.
* `await orchestrator.cancel_task(task_id)` withdraws pending tasks and requests local worker cancellation, then attempts delegated descendants. The result describes the root. A remote worker cannot be stopped through this method. Cancellation uses the existing failed status with a cancellation message. An external build already running may finish before cancellation returns. Check the Forge ledger for its outcome.
