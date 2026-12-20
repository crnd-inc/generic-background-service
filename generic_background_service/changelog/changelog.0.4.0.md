- [ADD] `AbstractBackgroundServiceSupervisor`: a database worker that runs a
  child worker (`AbstractBackgroundServiceChildWorker`), each in its own
  thread, for each key its `get_children()` returns, so parts of the work
  for a database do not wait for one another. Children start, stop and
  restart as the keys and their params change, and stop with the
  supervisor. They share its registry: a change signaled by another process
  rebuilds it once, not once per child.

  Two children never run for the same key: a changed key waits for its
  previous child to finish, and a stopping supervisor waits for all its
  children. A child that does not stop within `_children_shutdown_timeout`
  (20 seconds by default) is logged and makes the supervisor stuck.
