# External diff (`data_diff`) — applying to the merged referentiel tables

> **Scope**: the applier that consumes the **external** rows of the `data_diff`
> inbox (`adresse`, `rnb`, `parcelle`) and writes them to the
> `referentiel_adresse` / `referentiel_rnb` / `referentiel_parcelle` tables of
> the main database, in SQL, in the transaction of the batch's status marks.
>
> **Code**: `app/services/data_diff/external.py` (run loop, planning,
> classification, counters), `app/services/referentiel_write_repository.py` (the
> write port), `app/schemas/data_diff/external_payload.py` (payload contract),
> `app/worker/tasks/data_diff_external.py` (periodic task).

| | |
| ----------------------- | ------------------------------------------------------------------- |
| **Source of truth**     | the data team (the app and the BAN are executors only)               |
| **Write target**        | `referentiel_{adresse,rnb,parcelle}`, one transaction per batch      |
| **Structural decision** | no conflict resolution: `new` wins as soon as the row exists         |
| **Kill switch**         | `DATA_DIFF_EXTERNAL_ENABLED` (false by default: nothing is written)  |

---

## 1. Purpose and scope

Consume the **external** rows of `data_diff` (`adresse`, `rnb`, `parcelle`) and
apply them to the merged `referentiel_*` tables.

Out of scope:

- **internal** diffs (`site`, `batiment`, `pdl`, …), handled by a separate
  applier;
- the backend `adresse` table (a cache fed by `sync_adresses`) — never written by
  this applier;
- the frontend / admin screens (the backend admin endpoints are in scope).

## 2. Context

### 2.1 The `data_diff` queue

Inbox table written by the data team (COPY), consumed by the app:

- `status ∈ {pending, processing, processed, skipped}`, `skip_reason`,
  `last_error`, `processed_at`; nullable `diff_payload` (a bare event carries
  none, and every payload is kept once written);
- dedicated claim index: `ix_data_diff_claim (table_name, id) WHERE status='pending'`;
- `id` is the only ordering key; `batch_id` is a generation timestamp.

### 2.2 Two disjoint families

`EXTERNAL_DIFF_TABLES = {adresse, rnb, parcelle}` — the tables the data team
owns. An event for any other table is `skipped/unknown_table`: the applier claims
its own family only.

### 2.3 The target

The merged tables are loaded in bulk outside the application (a dump restored in a
shadow schema, then promoted into `public`), and this applier is the only writer:
the data team's events arrive row by row, and each one converges the row to the
state it describes.

## 3. Decisions

| #   | Decision                                                                                            | Why                                                                                     |
| --- | --------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| D1  | **No conflict resolution**: `old` never gates a write; `new` wins as soon as the row exists          | the data team's data is the target, not the current state or the BAN                   |
| D2  | `update` + key absent → `skipped/target_not_found` (never turned into a create)                      | the payloads only carry changed columns: an upsert would insert NULLs and fail          |
| D3  | `insert` + row present → upsert; `delete` + row absent → `processed`                                 | the target state already holds; replaying is idempotent                                 |
| D4  | The current-state read stays mandatory, one query per batch                                          | required by D2; a whole batch is one `SELECT … WHERE pk = ANY(:keys)`                   |
| D5  | No write when the target already holds `new` (geometry within 1 m, text exact)                       | sub-metre phantoms and replays are a large share of the traffic: ~35 % fewer writes     |
| D6  | `old` is kept as diagnostics only → a `drift_old_mismatch` counter per run                           | consistent with D1                                                                      |
| D7  | Every failure is classified by **SQLSTATE**, not by the fact that it failed                          | a row-level code is isolable; a configuration code stops the table; a transient one retries |
| D8  | **Fill missing NOT NULL columns from the current row** before any upsert                             | PostgreSQL validates NOT NULL on the proposed tuple *before* conflict resolution        |
| D9  | Geometries: hex EWKB SRID 4326 through `ST_GeomFromEWKB`; GeoJSON accepted, Polygon promoted         | the payload already emits EWKB: no WKT round trip, no coordinate rounding               |
| D10 | No `attempts` counter; no schema change on the backend side                                          | row-level isolation + the permanent/transient split cover the failure modes             |

## 4. Payload contract (input)

Module `app/schemas/data_diff/external_payload.py`, sibling of the internal
contract which keeps refusing these tables.

| table      | key                           | writable columns                                                                 | geometries                                   | NOT NULL on insert                      |
| ---------- | ----------------------------- | -------------------------------------------------------------------------------- | -------------------------------------------- | --------------------------------------- |
| `adresse`  | `cle_interop_ban` (≤ 30)      | `numero, rep, nom_voie, code_postal, code_insee, nom_commune, nom_ld, position`   | `position`: Point 4326 (nullable)            | `code_postal, code_insee, nom_commune`  |
| `rnb`      | `rnb_id`                      | `emprise, position, cle_interop_ban` (`list[str]`), `hauteur` (`int4`, nullable, cm, ≥ 0) | `emprise`: MultiPolygon, `position`: Point   | `position, cle_interop_ban`             |
| `parcelle` | `reference_cadastrale` (≤255) | `emprise`                                                                         | `emprise`: MultiPolygon                      | —                                       |

Validation rules (every failure maps to an existing `skip_reason`):

- the key present inside `new`/`old` is **ignored** (same convention as `id` for
  internal tables);
- `new` required for `insert`/`update`, absent for `delete`; explicit `null`
  means "write NULL"; absent key means "column untouched";
- `insert` must carry every NOT NULL column;
- geometries: hex EWKB SRID 4326 **or** GeoJSON; **Polygon accepted and promoted
  to MultiPolygon** for `emprise`; an SRID other than 4326 → `invalid_payload`;
- a table outside `EXTERNAL_DIFF_TABLES` (including an internal table) →
  `unknown_table`.

### 4.1 Real payload fixtures (use them in tests)

```jsonc
// adresse / insert — full row, key repeated inside `new`, explicit nulls allowed
{"key": {"cle_interop_ban": "03286_0n7pad_00016"},
 "new": {"rep": null, "nom_ld": "Fromenteau", "numero": 16, "nom_voie": "Chemin de Fromenteau",
         "position": "0101000020E6100000DB4FC6F830BB0A4057790261A7444740",  // pragma: allowlist secret
         "code_insee": "03286", "code_postal": "03400", "nom_commune": "Toulon-sur-Allier",
         "cle_interop_ban": "03286_0n7pad_00016"}}

// adresse / update — changed columns only, no key inside new/old
{"key": {"cle_interop_ban": "01004_0650_00029"},
 "new": {"position": "0101000020E6100000EE26F8A6E97315407E8E8F1667FA4640"},  // pragma: allowlist secret
 "old": {"position": "0101000020E610000003081F4AB47415404D8578245EFA4640"}}  // pragma: allowlist secret

// adresse / delete — no `new`, full old row, key repeated inside `old`
{"key": {"cle_interop_ban": "11228_z2h0ir_00052"},
 "old": {"rep": null, "nom_ld": null, "numero": 52, "nom_voie": "chemin de Faris",
         "position": "0101000020E61000000B2AAA7EA59300401F6ADB300A924540",  // pragma: allowlist secret
         "code_insee": "11228", "code_postal": "11240", "nom_commune": "Mazerolles-du-Razès",
         "cle_interop_ban": "11228_z2h0ir_00052"}}

// rnb / insert — shape derived from the table contract
{"key": {"rnb_id": "ABC1234567"},
 "new": {"position": "0101000020E6100000…", "emprise": "0106000020E6100000…",
         "cle_interop_ban": ["75115_8669_00001"], "hauteur": 1200}}

// parcelle / update
{"key": {"reference_cadastrale": "75115000AB0045"},
 "new": {"emprise": "0106000020E6100000…"}, "old": {"emprise": "0106000020E6100000…"}}
```

Edge cases to keep in the fixtures: a key with a space and a `°`
(`07228_0106_00001_lot n°12`), a key with a comma, a Polygon `emprise` (must be
promoted), a sub-metre "phantom" position, and a delete with no `new` key at all.

## 5. Write protocol

### 5.1 Statements

One `INSERT … ON CONFLICT (pk) DO UPDATE SET … = EXCLUDED.…` per group of rows
sharing the same column set, one `DELETE … RETURNING pk` per chunk of keys, one
`SELECT … WHERE pk = ANY(:keys)` for the current state.

Every **write** runs inside the caller's transaction, `SAVEPOINT`-guarded: a
refused row must not abort the batch, otherwise the row-by-row isolation that
finds the offender could not replay the others. The state read is not savepointed
— a `SELECT` that fails aborts the batch, which is given back whole.

### 5.2 Geometries

Hex EWKB in, hex EWKB out, through
`ST_GeomFromEWKB(decode(:p, 'hex'))`. The current-state read returns geometries
as hex EWKB too (`encode(ST_AsEWKB(col), 'hex')`), so the "already satisfied"
comparison compares like with like, bit for bit: no serialisation geometry
rounding can make an untouched row look modified.

### 5.3 SQLSTATE → action

| SQLSTATE                                                                      | exception                        | applier's reaction                                    |
| ----------------------------------------------------------------------------- | -------------------------------- | ----------------------------------------------------- |
| `23502, 22001, 22023, 22P02, XX000`, and the whole `22` class                  | `ReferentielWriteError`          | row level: isolate the rows, `skipped/invalid_payload` |
| `42P01, 42703, 42501`                                                          | `ReferentielWriteForbiddenError` | configuration: stop the table, fail the job            |
| `40001, 40P01, 57014, 55P03, 57Pxx, 25P03, 08xxx, 53xxx`, pool timeout         | `ReferentielWriteTransientError` | give the batch back, stop the table, retry the job     |
| every other                                                                   | `ReferentielWriteError`          | permanent: stop the table, fail the job                |

A row-level code is the only one the applier may turn into a `skipped` row:
marking the data team's events `skipped` on a configuration failure would lose
them silently.

## 6. Algorithm

### 6.1 Run loop

```
for each table in EXTERNAL_TABLES:
    reclaim_stale_processing(table)                   # processing + updated_at < now()-900s → pending
    while budget remains:
        batch = claim_pending(table, 500)             # ORDER BY id, FOR UPDATE SKIP LOCKED
        if batch is empty: break
        validate → plan → read state → classify → write → mark terminal
        on transient error: batch → pending, STOP this table, raise (Procrastinate retry)
```

The status is the lease: `processing` (claimed in its own transaction, committed
before the first write), then `processed`/`skipped`. A killed worker leaves
`processing` rows which `reclaim_stale_processing` recovers **before** any new
claim (otherwise a newer event would be applied before an older one).

### 6.2 SQL

```sql
-- reclaim (per table, before the first claim)
UPDATE data_diff
SET status = 'pending', last_error = 'reclaimed: stale processing lease',
    updated_at = now()
WHERE table_name = :table AND status = 'processing'
  AND updated_at < now() - make_interval(secs => :stale_seconds);

-- claim
WITH claimed AS (
  SELECT id FROM data_diff
  WHERE table_name = :table AND status = 'pending'
  ORDER BY id LIMIT :n
  FOR UPDATE SKIP LOCKED
)
UPDATE data_diff d SET status = 'processing', updated_at = now()
FROM claimed c WHERE d.id = c.id
RETURNING d.id, d.diff_id, d.diff_type, d.diff_payload, d.changed_columns;

-- terminal marks (same shape for processed / skipped / pending)
UPDATE data_diff
SET status = 'processed', processed_at = now(), last_error = NULL, skip_reason = NULL,
    updated_at = now()
WHERE id = ANY(:ids);
```

### 6.3 Batch planning

1. **Local validation** → terminal `skipped` for out-of-contract payloads.
2. **Dedupe by key, keep the highest `id`** (two events of one key in a batch
   would make a single upsert collide). Superseded events are marked `processed`
   without a write.
3. **One current-state read for the whole batch** → the rows that exist.

### 6.4 Classification (after the state read)

| case                                        | outcome                                                  |
| ------------------------------------------- | -------------------------------------------------------- |
| `update` + key absent                        | `skipped/target_not_found` (D2)                          |
| `insert` + key absent                        | write                                                    |
| `delete` + key absent                        | `processed` (target state already reached)               |
| present + target already holds `new`         | `processed`, no write (D5)                               |
| present + `old` does not match               | **write anyway** (D1), increment `drift_old_mismatch`    |
| anything else                                | write                                                    |

### 6.5 Write-row construction (D8)

```
row = { pk… } ∪ new_columns ∪ { NOT NULL columns missing from new ← current state }
```

- the key comes from `key` (an `update` does not repeat it);
- missing NOT NULL columns are filled from the current-state read (the upsert
  only updates the columns provided);
- rows are **grouped by identical column set** before the statement, and groups
  are capped by `data_diff_external_max_request_bytes`; a group is also split
  under PostgreSQL's 65535 bind parameters per statement.

### 6.6 Statuses and bookkeeping

| transition           | row update                                                                  |
| -------------------- | --------------------------------------------------------------------------- |
| claim                | `status='processing'`, `updated_at=now()` (committed immediately)            |
| processed            | `status='processed'`, `processed_at=now()`, `last_error=NULL`, payload kept  |
| skipped              | `status='skipped'`, `skip_reason`, `last_error`, `processed_at` unchanged    |
| given back           | `status='pending'`, `last_error=<cause>`                                    |
| dry run              | `status='pending'`, `last_error` kept: the rows are given back unchanged     |

A batch commits **once**, at the end: its rows and its marks share the
transaction, so a failure gives the whole batch back — decided rows included,
their classification being deterministic.

## 7. Modules, settings, task, endpoints

### 7.1 Modules

```text
app/schemas/data_diff/external_payload.py   contract + registry (EXTERNAL_TABLE_SPECS)
app/services/data_diff/queue.py             claim / marks / stats (shared with the internal applier)
app/services/data_diff/external.py          drain_external_diffs(session, *, dry_run=False, writer=None) -> counters
app/services/referentiel_write_repository.py fetch_rows / upsert_rows / delete_rows
app/worker/tasks/data_diff_external.py      drain_external_diffs_periodic(timestamp)
```

### 7.2 Settings (`RnbReferentielSettings`)

| field                                            | default       | purpose                                           |
| ------------------------------------------------ | ------------- | ------------------------------------------------- |
| `data_diff_external_enabled`                     | `false`       | global kill switch                                |
| `data_diff_external_cron`                        | `0 * * * *`   | hourly periodic tick (immediate exit when the queue is empty) |
| `data_diff_external_budget_seconds`              | `3000`        | per-run budget (50 min, < cron period)            |
| `data_diff_external_max_batches_per_run`         | `30_000`      | hard cap, high enough for the budget to bind first |
| `data_diff_external_batch_size`                  | `500`         | claim size                                        |
| `data_diff_external_max_request_bytes`           | `2_000_000`   | splits large geometry payloads                    |
| `data_diff_external_delete_chunk_size`           | `100`         | keys per `DELETE`                                 |
| `data_diff_external_stale_processing_seconds`    | `900`         | dead-lease recovery                               |
| `data_diff_external_geometry_tolerance_m`        | `1.0`         | "already up to date" detection (`0` = rewrite everything) |
| `data_diff_external_skip_noop_writes`            | `true`        | D5                                                |

A new key must be added to `.env.example` by hand **and** to the encrypted files
`deployment/env/*.env.enc.yaml`; `scripts/hooks/check_env_sync.py` only keeps the
encrypted files consistent with each other.

### 7.3 Task wiring

- `"app.worker.tasks.data_diff_external"` in `App.import_paths`
  (`app/worker/app.py`);
- `TASK_REGISTRY["drain_external_diffs"] = external.drain_external_diffs` in
  `app/worker/tasks/admin_task.py` (manual trigger);
- only `ReferentielWriteTransientError` is retried (`RetryStrategy`, 3 attempts);
- the task always runs, and the service returns zeroed counters (``enabled:
  false``) when `data_diff_external_enabled` is false.

### 7.4 Admin endpoints

| endpoint                                   | behaviour                                                                 |
| ------------------------------------------ | ------------------------------------------------------------------------- |
| `GET /admin/data-diff/stats`               | `DataDiffStatsResponse`: `pending_by_table`, `oldest_pending_at`, `last_processed_at` |
| `GET /admin/data-diff?status=&table_name=&limit=` | `DataDiffListResponse` for diagnostics (truncated payload preview)  |
| `POST /admin/data-diff/external/drain?dryRun=<bool>` | defers `run_admin_task` with `task_name="drain_external_diffs"`, `queueing_lock="data-diff-external"`, 409 when the lock is held or the drain is disabled; returns `AdminTaskRunCreateResponse`. A dry run writes nothing and does not consume the queue (the claimed rows go back to `pending` unchanged). The runbook spelling `dry_run` is accepted too |

All routes use `authorize(..., ModuleEnum.administration, op_from="global")`.

### 7.5 Observability

Run result, returned by `drain_external_diffs`, stored in `admin_task_run.result`
for manual runs and logged once per periodic run:

```json
{"enabled": true, "dry_run": false,
 "claimed": 500, "written": 320, "already_satisfied": 170, "superseded": 3,
 "skipped": {"target_not_found": 10}, "drift_old_mismatch": 37, "reclaimed": 0,
 "per_table": {"adresse": {"claimed": 500, "written": 320, "already_satisfied": 170, "skipped": 10}},
 "pending_left": true}
```

- `written + already_satisfied + sum(skipped.values()) == claimed` holds in every
  branch, live or dry run (invariant asserted in tests);
- `drift_old_mismatch` counts the rows whose `old` did not match the current
  state (replays, older vintages, phantoms): the signal that the data team's
  batch is getting stale;
- queue-level health comes from `GET /admin/data-diff/stats`;
- Sentry: transient/configuration failures are raised by the task (job failed);
  row-level skips are not errors and never raise;
- one INFO per run with the counters, one WARNING per table stopped on a
  transient failure, with the SQLSTATE.

## 8. Deployment and operations

| step | content                                                                                       |
| ---- | --------------------------------------------------------------------------------------------- |
| 1  | load the merged tables (dump restored in a shadow schema, then promoted) — the applier writes them, it never loads them |
| 2  | `DATA_DIFF_EXTERNAL_ENABLED=true`, `DATA_DIFF_EXTERNAL_BATCH_SIZE` low at first                |
| 3  | a `dryRun` pass on the manual endpoint, then a small live run; watch the counters              |
| 4  | raise the batch size once the throughput is known                                              |

Monitoring: `pending_by_table`, `oldest_pending_at`, `drift_old_mismatch`, the
`"reached its batch cap"` log line (a guard-rail that must not bind before the
budget), and the duration of a pass against the worker's other jobs.

Rollback: set `DATA_DIFF_EXTERNAL_ENABLED=false` — jobs in flight finish their
current batch and stop. Nothing is reverted on the schema side.

With the hourly tick and its 50-minute budget, a backlog is drained in slices of
at most ~50 minutes per hour; a worker killed mid-pass leaves its rows
`processing` until the next pass recovers the lease (only leases older than
15 min are reclaimed). A pass holds one worker slot for up to ~50 min: alerting on
`oldest_pending_at` and the cadence of the other admin jobs must tolerate that.

## 9. Tests

- `tests/unit/services/data_diff/test_external.py` — the classification, the
  counters, the recovery and the isolation, against a scripted writer;
- `tests/integration/services/test_data_diff_external_drain.py` — the same rules
  against a real database, plus the queue helpers and the SQLSTATE mapping;
- `tests/unit/schemas/data_diff/test_external_payloads.py` — the payload
  contract;
- `tests/integration/db/test_referentiel_write_repository.py` — the write port
  itself (upsert, delete set comparison, savepoints, error mapping).

The payload fixtures of §4.1 are the ones the tests replay: keep them in sync
with what the data team actually sends.

## 10. Risks and limits

| risk                                                                                    | handling                                                                       |
| --------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| "always apply" (D1) rewrites a position the data team has not touched to an older value   | accepted (they are the source of truth); `drift_old_mismatch` makes it visible   |
| `target_not_found` updates the applier cannot resolve                                    | writer-side fix (full-row `insert`s); dedicated counter in the run summary      |
| volume (`adresse` ~28M, `rnb` ~45M, `parcelle` ~93M rows)                                | budgeted runs, byte-capped statements, global kill switch                       |
| "already up to date" within 1 m: the target may differ from the payload by less than that | deliberate; `geometry_tolerance_m=0` rewrites everything                        |
| a batch holds its transaction while it writes                                            | a batch is bounded (500 diffs, byte-capped statements) and is drained a slice at a time      |
