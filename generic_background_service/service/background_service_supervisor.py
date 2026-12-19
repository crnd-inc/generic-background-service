import logging
import threading
import time

import odoo

from .background_service_worker import AbstractBackgroundServiceWorker

_logger = logging.getLogger(__name__)

# Default pause between two updates of a supervisor's children (seconds)
DEFAULT_SUPERVISOR_INTERVAL = 3

# Default time a stopping supervisor waits for its children (seconds). The
# service waits for the supervisor and its children together for its own
# _shutdown_timeout, 30 seconds by default.
DEFAULT_CHILDREN_SHUTDOWN_TIMEOUT = 20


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
        and the children keep running. The children stop when the
        supervisor stops.

        The children use the registry of the supervisor, and check it for
        changes signaled by other processes through the supervisor: a change
        rebuilds the registry once, instead of once for every child.
    """

    _supervisor_interval = DEFAULT_SUPERVISOR_INTERVAL
    _children_shutdown_timeout = DEFAULT_CHILDREN_SHUTDOWN_TIMEOUT

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # {key: (child, params it was started with)}
        self._children = {}
        # Children told to stop, that may still be running
        self._stopping_children = []
        # Held while the registry is checked for changes (see _get_registry)
        self._registry_lock = threading.Lock()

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
            with, the child is restarted.

            Must be implemented by subclass.
        """
        raise NotImplementedError

    def get_sleep_timeout(self) -> float:
        return self._supervisor_interval

    def run_service(self):
        self.update_children(self.get_children())

    def update_children(self, children: dict):
        """ Make the running children match ``children``: {key: params}.

            A new key gets a child. The child of a key that is gone, or whose
            params changed, is told to stop; a changed key gets its new child
            on a later call, once the previous child has stopped, so that two
            children never run for the same key. A child whose thread ended
            on its own (its on_init() or on_error() raised) is started again.
        """
        self._stopping_children = [
            child for child in self._stopping_children if child.is_alive()]
        for key, (child, params) in list(self._children.items()):
            if not child.is_alive():
                del self._children[key]
            elif key not in children or children[key] != params:
                child.worker_stop()
                self._stopping_children.append(child)
                del self._children[key]

        stopping_keys = {
            child.worker_key for child in self._stopping_children}
        child_class = self.get_child_class()
        for key, params in children.items():
            if key in self._children or key in stopping_keys:
                continue
            child = child_class(self, key, params)
            child.start()
            self._children[key] = (child, params)

    def is_stuck(self) -> bool:
        """ True if any child still running is stuck, including the ones
            told to stop.
        """
        # The service calls this from its own thread: take copies first
        children = [child for child, _params in tuple(self._children.values())]
        children += tuple(self._stopping_children)
        return any(
            child.is_stuck() for child in children if child.is_alive())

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
        """ Stop all children, and wait up to _children_shutdown_timeout
            for them to finish.
        """
        children = [child for child, _params in self._children.values()]
        children += self._stopping_children
        self._children = {}
        self._stopping_children = []
        for child in children:
            child.worker_stop()

        deadline = time.monotonic() + self._children_shutdown_timeout
        for child in children:
            child.join(max(deadline - time.monotonic(), 0))
            if child.is_alive():
                _logger.warning(
                    "Child worker %s did not stop within %s seconds",
                    child.worker_name, self._children_shutdown_timeout)
