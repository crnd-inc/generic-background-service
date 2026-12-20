import copy
import logging
import threading
import time

import odoo

from .background_service_worker import AbstractBackgroundServiceWorker

_logger = logging.getLogger(__name__)

# Default pause between two updates of a supervisor's children (seconds)
DEFAULT_SUPERVISOR_INTERVAL = 3

# Default time a child told to stop has to finish (seconds), before it is
# logged and counts as stuck
DEFAULT_CHILD_STOP_TIMEOUT = 20


class AbstractBackgroundServiceChildWorker(AbstractBackgroundServiceWorker):
    """ Worker that a supervisor runs in its own thread for one of its keys
        (see AbstractBackgroundServiceSupervisor).

        It works as any service worker: run_service(), get_sleep_timeout(),
        on_init(), on_error() and on_shutdown(). Its params are the ones
        that the supervisor's get_children() returned for its key.
    """

    def __init__(self, supervisor, key, params):
        super().__init__(
            supervisor._worker_service_name,
            supervisor._worker_dbname,
            params)
        self._worker_supervisor = supervisor
        self._worker_key = key
        # The parent class named the thread after the service and the
        # database only
        self.name = self.worker_name

    @property
    def worker_key(self):
        """ Key of this child among the children of its supervisor.
        """
        return self._worker_key

    @property
    def worker_name(self) -> str:
        return "%s-%s" % (super().worker_name, self._worker_key)

    @property
    def worker_registry(self) -> odoo.modules.registry.Registry:
        return self._worker_supervisor.worker_registry

    def _get_registry(self) -> odoo.modules.registry.Registry:
        return self._worker_supervisor._get_registry()


class AbstractBackgroundServiceSupervisor(AbstractBackgroundServiceWorker):
    """ Worker of a database that runs a child worker, each in its own
        thread, for each key that get_children() returns.

        Use it when the work for a database splits into parts that must not
        wait for one another, for example one part per queue. The service
        runs the supervisor as its worker for the database, and
        get_child_class() gives the class of the children: a subclass of
        AbstractBackgroundServiceChildWorker.

        Every _supervisor_interval seconds, the supervisor reads
        get_children() and updates the children to it (see
        update_children()). If get_children() raises, the error is logged
        and the children keep running.

        Two children never run for the same key. A child told to stop
        finishes its current run_service() first, and its key has no other
        child until then. For the same reason the supervisor, when it stops,
        ends only after all its children: the service starts a new
        supervisor for the database once this one has ended.

        A thread that hangs cannot be stopped, so a child that hangs is not
        replaced. It is logged and makes the supervisor stuck when one
        run_service() call exceeds the _run_service_timeout of the child
        class (no limit by default), or when the child was told to stop and
        did not within _child_stop_timeout. In worker mode, a service
        with _die_on_stuck_timeout set then restarts its process, and with
        it all the children.

        Example::

            class QueueWorker(AbstractBackgroundServiceChildWorker):

                def run_service(self):
                    with self.with_env() as env:
                        env['my.queue'].browse(self.worker_key).process()

                def get_sleep_timeout(self):
                    return self._worker_params['interval']

            class QueueSupervisor(AbstractBackgroundServiceSupervisor):

                def get_child_class(self):
                    return QueueWorker

                def get_children(self):
                    with self.with_env() as env:
                        return {
                            queue.id: {'interval': queue.interval}
                            for queue in env['my.queue'].search([])
                        }

        The children use the registry of the supervisor, and check it for
        changes signaled by other processes through the supervisor: a change
        rebuilds the registry once, instead of once for every child.
    """

    _supervisor_interval = DEFAULT_SUPERVISOR_INTERVAL
    _child_stop_timeout = DEFAULT_CHILD_STOP_TIMEOUT

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # {key: (child, copy of the params it was started with)}
        self._children = {}
        # Children told to stop, that may still be running:
        # {child: time.monotonic() when it was told}
        self._stopping_children = {}
        # Those of them that did not stop in time
        self._overdue_children = set()
        # Children of _children already logged as stuck
        self._stuck_children = set()
        # Held while the registry is built or checked for changes.
        # Reentrant: _get_registry() reads worker_registry while holding it.
        self._registry_lock = threading.RLock()

    def get_child_class(self):
        """ Return the class of the children: a subclass of
            AbstractBackgroundServiceChildWorker.

            Must be implemented by subclass.
        """
        raise NotImplementedError

    def get_children(self) -> dict:
        """ Return the children that must run now, as {key: params}.

            The key names the child (and its thread). The params are given
            to the child; when they differ (!=) from the ones it was started
            with, the child is restarted. They must be plain data: a copy
            (copy.deepcopy) is kept to compare with.

            Must be implemented by subclass.
        """
        raise NotImplementedError

    def get_sleep_timeout(self) -> float:
        return self._supervisor_interval

    def run_service(self):
        self._log_stuck_children()
        children = self.get_children()
        # A stop request during get_children() has stopped the children:
        # updating them now would start them again
        if not self.worker_is_stopped():
            self.update_children(children)

    def update_children(self, children: dict):
        """ Make the running children match ``children``: {key: params}.

            A new key gets a child. The child of a key that is gone, or whose
            params changed, is told to stop; a changed key gets its new child
            on a later call, once the previous child has stopped, so that two
            children never run for the same key. A child whose thread ended
            on its own (its on_init() or on_error() raised) is started again.
            A child that cannot be started is logged, and tried again on the
            next call; the other keys are not affected.
        """
        self._check_stopping_children()
        for key, (child, params) in list(self._children.items()):
            if not child.is_alive():
                del self._children[key]
            elif key not in children or children[key] != params:
                self._stop_child(key)

        stopping_keys = {
            child.worker_key for child in self._stopping_children}
        child_class = self.get_child_class()
        for key, params in children.items():
            if key in self._children or key in stopping_keys:
                continue
            try:
                # Copied first: the child may change the params it is given
                started_params = copy.deepcopy(params)
                child = child_class(self, key, params)
                child.start()
            except Exception:
                _logger.error(
                    "Failed to start child %s of service worker %s",
                    key, self.worker_name, exc_info=True)
                continue
            self._children[key] = (child, started_params)

    def _stop_child(self, key):
        """ Tell the child of the key to stop, without waiting for it.
        """
        child, _params = self._children[key]
        child.worker_stop()
        # Added before it is removed: is_stuck(), called from another
        # thread, must find it in one of the two
        self._stopping_children[child] = time.monotonic()
        del self._children[key]

    def _check_stopping_children(self):
        """ Forget the children that have stopped, and log, once, each one
            that has not within _child_stop_timeout.
        """
        for child, stopped_at in list(self._stopping_children.items()):
            if not child.is_alive():
                del self._stopping_children[child]
                self._overdue_children.discard(child)
            elif (child not in self._overdue_children
                    and time.monotonic() - stopped_at
                    >= self._child_stop_timeout):
                self._overdue_children.add(child)
                _logger.warning(
                    "Child worker %s did not stop within %s seconds. "
                    "No other child is started for its key until it does.",
                    child.worker_name, self._child_stop_timeout)

    def _log_stuck_children(self):
        """ Log each child when it becomes stuck. The service does not say
            which one it is, and logs nothing at all when its
            _die_on_stuck_timeout is 0.
        """
        stuck = {
            child for child, _params in self._children.values()
            if child.is_alive() and child.is_stuck()}
        for child in stuck - self._stuck_children:
            _logger.warning("Child worker %s is stuck", child.worker_name)
        self._stuck_children = stuck

    def is_stuck(self) -> bool:
        """ True if the supervisor itself is stuck, or any child still
            running is stuck, or was told to stop and did not within
            _child_stop_timeout.
        """
        if super().is_stuck():
            return True
        # The service calls this from its own thread: take copies first
        children = [child for child, _params in tuple(self._children.values())]
        children += tuple(self._stopping_children)
        return any(
            child.is_stuck() or child in self._overdue_children
            for child in children if child.is_alive())

    def worker_stop(self):
        res = super().worker_stop()
        # Told here too, not only when the supervisor's loop ends: the loop
        # may be blocked in get_children() while the children take new work
        for child, _params in tuple(self._children.values()):
            child.worker_stop()
        return res

    @property
    def worker_registry(self) -> odoo.modules.registry.Registry:
        # Children that start before the supervisor has used the database
        # would each build the registry
        with self._registry_lock:
            return super().worker_registry

    def _get_registry(self) -> odoo.modules.registry.Registry:
        # The children call this too. Under the lock, the first one to see a
        # change rebuilds the registry and the others get the new one, where
        # each checking on its own would rebuild it again.
        with self._registry_lock:
            return super()._get_registry()

    def _run(self):
        try:
            return super()._run()
        finally:
            # Before on_shutdown(), which may release what children use
            self._stop_children()

    def _stop_children(self):
        """ Stop all children, and wait until they have finished.

            The wait has no limit: once the supervisor's thread ends, the
            service starts a new supervisor, and that one would start a
            second child next to one still running here. On shutdown the
            service stops waiting after its own _shutdown_timeout.
        """
        for key in list(self._children):
            self._stop_child(key)
        while self._stopping_children:
            next(iter(self._stopping_children)).join(0.1)
            self._check_stopping_children()
