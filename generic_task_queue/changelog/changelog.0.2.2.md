**Progress tracking no longer loads every child on each completion**

With `_track_progress = True` (the default for `MultiPhaseTaskType`,
chunked and orchestrator background migrations), `on_child_done()` read
the state of each child to compute the parent's progress. Reading one
field loads every column of the records, including `task_params`,
`task_result` and tracebacks, and the hook runs once per finished child:
a wave of N children loaded N² full rows, in the finished child's task
thread.

The default and the multi-phase `on_child_done()` now count terminal and
total children with a single grouped query, without loading the child
records.
