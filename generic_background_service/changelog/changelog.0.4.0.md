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
