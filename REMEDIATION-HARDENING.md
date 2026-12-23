# HGAO v1.1.0 hardening remediation

Base: `d9391439b1136596ca4e31384c5647016fa700e1` (`audit/hgao-v1.1.0`)

Branch: `fix/hgao-v1.1.0-hardening`

## Changes

1. **Outbox crash recovery**
   - SQLite and PostgreSQL claims now carry a per-claim fencing token.
   - `IN_FLIGHT` rows are eligible for reclaim after the 60-second claim lease expires.
   - Completion/failure updates require the current claim token; a stale dispatcher cannot finalize a reclaimed row.
   - SQLite migrates existing databases by adding `claim_token`; PostgreSQL migration 002 adds it idempotently.
   - Delivery remains at-least-once. A real receiver must deduplicate using the stable `idempotency_key`.

2. **CLI delivery safety**
   - `outbox --drain` now fails closed with exit code 2 and `BLOCKED`.
   - The CLI has no configured external delivery adapter. Printing a record to stdout is not delivery and must not mark it `DONE`.
   - Listing outbox records remains read-only. A caller may use `OutboxDispatcher` only with a real delivery handler.

3. **Worker lease fencing**
   - Runtime generates a unique owner token for each lease acquisition; configured `worker_id` is no longer used as the lease identity.
   - SQLite and PostgreSQL reject takeover while an owner has an active or incomplete lease.
   - Heartbeat renewal and protected writes reject expired leases, even if no replacement worker has acquired the run yet.
   - Runtime now rejects stores without acquire/renew/release lease capabilities at construction; there is no legacy no-lease execution mode.
   - Lease owner and lease-loss state are context-local, so concurrent runs on one GraphRuntime instance cannot overwrite each other's owner state.
   - Heartbeat errors mark the run lease-lost; the runtime checks lease state again after node execution and before checkpointing.

## Regression coverage added

- Two runtime instances with the same configured worker ID cannot concurrently acquire one run.
- Incomplete lease state fails closed.
- Expired lease cannot be renewed or used for protected writes.
- Outbox claim can be reclaimed after process restart/lease expiry.
- A stale outbox claim token cannot acknowledge the reclaimed row.
- CLI drain is blocked and leaves pending rows untouched without a delivery adapter.
- One GraphRuntime instance can execute distinct runs concurrently without sharing lease state.
- Runtime construction rejects a store without mandatory lease capabilities.

## Verification status

**NOT RUN.** Regression tests have been added, but no test suite, database integration test, workflow, deployment, PR, or merge has been executed as part of this remediation. The new regression tests are authored but remain unverified until run in a suitable environment.

PostgreSQL behavior requires a real PostgreSQL integration run. External delivery semantics still require a configured receiver that honors `idempotency_key`.
