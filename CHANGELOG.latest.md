# Changelog

## Release 18.0.1.5.0 (2026-Dec-23 17:24:12)

### Updated addons

- `test_generic_task_queue` (18.0.0.1.0 -> 18.0.0.1.3)
- `generic_task_queue` (18.0.0.2.0 -> 18.0.0.2.4)
- `generic_background_service` (18.0.0.3.0 -> 18.0.0.4.1)
- `test_generic_background_service` (18.0.0.2.2 -> 18.0.0.2.4)

### Notable changes

#### Addon `generic_task_queue`

##### Version 0.2.3
**`RetryTask` raised from `on_all_children_done` fails the parent**

The waiting-parent check left such a parent `waiting` and re-ran the hook
on every poll cycle, forever: these re-runs were not counted as attempts,
so `retry_policy`, `max_retries` and the requested delay were all ignored.
The parent also kept a slot of the per-cycle waiting-parent batch.

It now fails like any other hook error, and `on_failure` runs with the
`RetryTask`. Only `execute()` can request a retry. For a multi-phase task
this means the first phase's planning can still retry, but later phases
(planned in `on_all_children_done`) cannot.

As after any failure, a `retry_any` parent with retries left is then
requeued: `execute()` runs again from the start and spawns its children
again, and the delay requested by `RetryTask` is not applied.

##### Version 0.2.2
**Progress tracking no longer loads every child on each completion**

With `_track_progress = True` (the default for `MultiPhaseTaskType` and
background migrations), `on_child_done()` read the state of each child to
compute the parent's progress. Reading one field loads every column of
the records, including `task_params`, `task_result` and tracebacks, and
the hook runs once per finished child: a wave of N children loaded N²
full rows, in the finished child's task thread.

The default and the multi-phase `on_child_done()` now count terminal and
total children with a single grouped query, without loading the child
records.

##### Version 0.2.1
**Waiting parents no longer stall behind older waiting parents**

A waiting parent completes only through the worker's poll-cycle check,
which took the 10 oldest waiting tasks. Ten old parents each waiting on a
newer waiting child (root → unit → chunk trees) kept that child out of
the batch, so neither could ever complete. Every poll also reloaded the
children of each still-busy parent, with all their columns.

The check now selects only waiting parents none of whose children is
active (`WAITING_CHECK_BATCH_SIZE` per cycle), so the batch goes to
parents that can complete and busy parents are not reloaded.


#### Addon `generic_background_service`

##### Version 0.4.0
- [ADD] `AbstractBackgroundServiceSupervisor`: a database worker that runs a
  child worker (`AbstractBackgroundServiceChildWorker`), each in its own
  thread, for each key its `get_children()` returns, so parts of the work
  for a database do not wait for one another. Children start, stop and
  restart as the keys and their params change, and stop with the
  supervisor. They share its registry: a change signaled by another process
  rebuilds it once, not once per child.

  Two children never run for the same key: a changed key waits for its
  previous child to finish, and a stopping supervisor waits for all its
  children. A child that does not stop within `_child_stop_timeout`
  (20 seconds by default) is logged and makes the supervisor stuck.
- [ADD] `_run_service_timeout` on workers: a worker whose single
  `run_service()` call runs longer than this many seconds is stuck. No limit
  by default. A supervisor also logs which child is stuck. Workers that
  override `is_stuck()` without calling `super()` are not affected.
- [CHG] A service with `_die_on_stuck_timeout` set restarts its process in
  worker mode when it stays stuck. Until now it only logged, unless the
  service overrode `_on_service_stuck()` to call `request_hard_reload()`.
- [FIX] No false "Registration of services is not allowed" warning for every
  service at startup. The warning for a service that is really loaded too late
  now names the right option, `server_wide_modules`.
- [FIX] Caches that a worker clears in `with_env()` are signaled to the other
  Odoo processes after the commit, as Odoo does for crons and requests. Until
  now those processes kept the cached data until something else signaled it.
  After an error the changes are reset instead.
  With nested `with_env()` blocks in one thread, the outermost one signals,
  after its own commit.


