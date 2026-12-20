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
