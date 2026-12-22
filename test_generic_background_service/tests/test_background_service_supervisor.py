import contextlib
import threading
import time
from unittest.mock import Mock, patch

from odoo.modules.registry import Registry
from odoo.tools import mute_logger

from odoo.addons.generic_background_service import (
    AbstractBackgroundServiceChildWorker,
    AbstractBackgroundServiceSupervisor,
)
from odoo.addons.generic_background_service.tests.common import (
    BackgroundServiceTestCase,
)

SERVICE_LOGGER = (
    'odoo.addons.generic_background_service.service'
    '.background_service')
SUPERVISOR_LOGGER = (
    'odoo.addons.generic_background_service.service'
    '.background_service_supervisor')
WORKER_LOGGER = (
    'odoo.addons.generic_background_service.service'
    '.background_service_worker')


class IdleChild(AbstractBackgroundServiceChildWorker):
    """ Child that idles until told to stop.

        Params: ``fail_on_create`` makes the constructor raise,
        ``fail_on_init`` makes on_init() raise, ``stuck`` makes is_stuck()
        true.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self._worker_params.get('fail_on_create'):
            raise RuntimeError("constructor failed")
        self.started = threading.Event()
        # Cleared by a test to keep the thread alive after a stop request
        self.may_stop = threading.Event()
        self.may_stop.set()

    def on_init(self):
        self.started.set()
        if self._worker_params.get('fail_on_init'):
            raise RuntimeError("on_init failed")

    def run_service(self):
        pass

    def get_sleep_timeout(self):
        return 0.05

    def is_stuck(self):
        return bool(self._worker_params.get('stuck')) or super().is_stuck()

    def on_shutdown(self):
        self.may_stop.wait(5)


class HangingChild(IdleChild):
    """ Child that, with the param ``hang``, stays in run_service() until
        told to stop, well over its time limit.
    """
    _run_service_timeout = 0.05

    def run_service(self):
        if self._worker_params.get('hang'):
            self._worker_event_stop.wait(10)


class StaticSupervisor(AbstractBackgroundServiceSupervisor):
    _supervisor_interval = 0.05

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.wanted = {}
        # Children still running when on_shutdown() was called
        self.alive_at_shutdown = None

    def get_child_class(self):
        return IdleChild

    def get_children(self):
        return self.wanted

    def on_shutdown(self):
        self.alive_at_shutdown = [
            child for child in threading.enumerate()
            if isinstance(child, IdleChild)
            and child._worker_supervisor is self]


class OneChildSupervisor(StaticSupervisor):
    _child_stop_timeout = 0.05

    def get_children(self):
        return {'a': {}}


class TestBackgroundServiceSupervisor(BackgroundServiceTestCase):

    def setUp(self):
        super().setUp()
        self.supervisor = self._create_worker(StaticSupervisor)
        self.addCleanup(self.supervisor._stop_children)

    def _children(self):
        return {
            key: child
            for key, (child, _params) in self.supervisor._children.items()
        }

    def _wait_until(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(condition())

    def _hold(self, child):
        """ Keep the child's thread running after a stop request, until the
            returned event is set.
        """
        self.assertTrue(child.started.wait(5))
        child.may_stop.clear()
        self.addCleanup(child.may_stop.set)
        return child.may_stop

    def test_starts_a_child_per_key(self):
        self.supervisor.update_children({'a': {'n': 1}, 'b': {'n': 2}})
        children = self._children()
        self.assertEqual(set(children), {'a', 'b'})
        for key, child in children.items():
            self.assertTrue(child.started.wait(5))
            self.assertEqual(child.worker_key, key)
            self.assertTrue(child.name.endswith('-%s' % key))
        self.assertEqual(children['b']._worker_params, {'n': 2})

    def test_unchanged_child_keeps_running(self):
        self.supervisor.update_children({'a': {'n': 1}})
        child = self._children()['a']
        self.supervisor.update_children({'a': {'n': 1}})
        self.assertIs(self._children()['a'], child)
        self.assertFalse(child.worker_is_stopped())

    def test_removed_key_stops_its_child(self):
        self.supervisor.update_children({'a': {}, 'b': {}})
        child_a = self._children()['a']
        self.supervisor.update_children({'b': {}})
        child_a.join(5)
        self.assertFalse(child_a.is_alive())
        self.assertEqual(set(self._children()), {'b'})

    def test_changed_params_restart_child_once_previous_stopped(self):
        self.supervisor.update_children({'a': {'n': 1}})
        old = self._children()['a']
        self.assertTrue(old.started.wait(5))
        old.may_stop.clear()

        self.supervisor.update_children({'a': {'n': 2}})
        self.assertTrue(old.worker_is_stopped())
        # The previous child is still finishing: no second child for 'a'
        self.supervisor.update_children({'a': {'n': 2}})
        self.assertNotIn('a', self._children())

        old.may_stop.set()
        old.join(5)
        self.supervisor.update_children({'a': {'n': 2}})
        new = self._children()['a']
        self.assertIsNot(new, old)
        self.assertEqual(new._worker_params, {'n': 2})

    @mute_logger(WORKER_LOGGER)
    def test_child_that_ended_is_started_again(self):
        self.supervisor.update_children({'a': {'fail_on_init': True}})
        first = self._children()['a']
        first.join(5)
        self.assertFalse(first.is_alive())

        self.supervisor.update_children({'a': {'fail_on_init': True}})
        second = self._children()['a']
        self.assertIsNot(second, first)
        self.assertTrue(second.started.wait(5))
        second.join(5)

    def test_stuck_child_makes_supervisor_stuck(self):
        self.supervisor.update_children({'a': {}})
        self.assertFalse(self.supervisor.is_stuck())
        self.supervisor.update_children({'a': {}, 'b': {'stuck': True}})
        self.assertTrue(self.supervisor.is_stuck())

    def test_stopped_supervisor_stops_children_before_on_shutdown(self):
        self.supervisor.wanted = {'a': {}, 'b': {}}
        self.supervisor.start()
        self._tracked_threads.append(self.supervisor)
        deadline = time.monotonic() + 5
        while len(self._children()) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        children = list(self._children().values())
        self.assertEqual(len(children), 2)

        self.supervisor.worker_stop()
        self.supervisor.join(5)
        self.assertFalse(self.supervisor.is_alive())
        self.assertEqual(self.supervisor.alive_at_shutdown, [])
        for child in children:
            self.assertFalse(child.is_alive())

    def test_children_check_the_registry_through_the_supervisor(self):
        child = IdleChild(self.supervisor, 'a', {})
        registry = Mock()
        registry.cursor.return_value = contextlib.nullcontext(self.env.cr)
        registry.manage_changes.return_value = contextlib.nullcontext()
        with patch.object(
                StaticSupervisor, '_get_registry',
                return_value=registry) as get_registry:
            with child.with_env() as env:
                self.assertIs(env.cr, self.env.cr)
        get_registry.assert_called_once_with()

    @mute_logger(SERVICE_LOGGER, SUPERVISOR_LOGGER)
    def test_service_waits_for_children_before_a_new_supervisor(self):
        """ A database that goes inactive and active again while a child
            finishes its work gets no second child for the same key.
        """
        db = self._get_test_dbname()
        service = self.create_service(OneChildSupervisor, [db])
        service.spawn_workers()
        supervisor = service._workers[db]
        self._tracked_threads.append(supervisor)
        deadline = time.monotonic() + 5
        while not supervisor._children and time.monotonic() < deadline:
            time.sleep(0.02)
        child, _params = supervisor._children['a']
        release = self._hold(child)

        service.set_active_dbs([])
        service.stop_workers()
        # Well over the supervisor's _child_stop_timeout
        supervisor.join(0.5)
        self.assertTrue(child.is_alive())
        self.assertTrue(supervisor.is_stuck())
        service.set_active_dbs([db])
        service.clean_workers()
        service.spawn_workers()
        self.assertIs(service._workers[db], supervisor)

        release.set()
        supervisor.join(5)
        self.assertFalse(supervisor.is_alive())
        self.assertEqual(supervisor.alive_at_shutdown, [])

    @mute_logger(SUPERVISOR_LOGGER)
    def test_child_that_cannot_start_does_not_affect_others(self):
        self.supervisor.update_children(
            {'a': {'fail_on_create': True}, 'b': {}})
        self.assertEqual(set(self._children()), {'b'})

    def test_child_that_does_not_stop_is_logged_once_and_stuck(self):
        self.supervisor._child_stop_timeout = 0
        self.supervisor.update_children({'a': {'n': 1}})
        child = self._children()['a']
        release = self._hold(child)

        with self.assertLogs(SUPERVISOR_LOGGER, level='WARNING') as logs:
            for __ in range(3):
                self.supervisor.update_children({'a': {'n': 2}})
        self.assertEqual(len(logs.records), 1)
        self.assertTrue(self.supervisor.is_stuck())

        release.set()
        child.join(5)
        self.supervisor.update_children({'a': {'n': 2}})
        self.assertFalse(self.supervisor.is_stuck())
        self.assertIn('a', self._children())

    def test_stop_reaches_children_while_get_children_is_blocked(self):
        blocked = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        child_class = Mock(side_effect=IdleChild)

        def get_children():
            if self.supervisor._children:
                blocked.set()
                release.wait(10)
            return {'a': {}}

        self.supervisor.get_child_class = lambda: child_class
        self.supervisor.get_children = get_children
        self.supervisor.start()
        self._tracked_threads.append(self.supervisor)
        self.assertTrue(blocked.wait(5))
        child = self._children()['a']

        self.supervisor.worker_stop()
        child.join(2)
        self.assertFalse(child.is_alive())

        release.set()
        self.supervisor.join(5)
        self.assertFalse(self.supervisor.is_alive())
        # The stopped child was not started again on the way out
        self.assertEqual(child_class.call_count, 1)

    def test_params_changed_in_place_restart_the_child(self):
        wanted = {'a': {'n': 1}}
        self.supervisor.update_children(wanted)
        child = self._children()['a']
        wanted['a']['n'] = 2
        self.supervisor.update_children(wanted)
        self.assertTrue(child.worker_is_stopped())

    def test_child_that_changes_its_params_is_not_restarted(self):
        self.supervisor.update_children({'a': {'n': 1}})
        child = self._children()['a']
        child._worker_params['n'] = 2
        self.supervisor.update_children({'a': {'n': 1}})
        self.assertIs(self._children()['a'], child)
        self.assertFalse(child.worker_is_stopped())

    def test_children_build_the_registry_once(self):
        self.supervisor._worker_registry = None
        registry = self.env.registry

        def build(_dbname):
            # Long enough for the other threads to ask for it too
            time.sleep(0.2)
            return registry

        children = [IdleChild(self.supervisor, key, {}) for key in 'abc']
        with patch.object(Registry, 'new', side_effect=build) as new:
            threads = [
                threading.Thread(target=getattr, args=(c, 'worker_registry'))
                for c in children]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(new.call_count, 1)

    def test_test_helpers_stop_the_children(self):
        worker = self.run_worker_once(OneChildSupervisor)
        self.addCleanup(worker._stop_children)
        self.assertEqual(worker.alive_at_shutdown, [])

        worker = self.run_worker_cycles(OneChildSupervisor)._inner
        self.addCleanup(worker._stop_children)
        self.assertEqual(worker.alive_at_shutdown, [])

    def test_hung_child_is_logged_once_and_makes_supervisor_stuck(self):
        self.supervisor.get_child_class = lambda: HangingChild
        self.supervisor.wanted = {'a': {'hang': True}, 'b': {}}
        with self.assertLogs(SUPERVISOR_LOGGER, level='WARNING') as logs:
            self.supervisor.run_service()
            self._wait_until(self.supervisor.is_stuck)
            self.supervisor.run_service()
            self.supervisor.run_service()
        self.assertEqual(len(logs.records), 1)
        self.assertIn(self._children()['a'].worker_name, logs.output[0])

    def test_supervisor_hung_in_get_children_is_stuck(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.supervisor._run_service_timeout = 0.05
        self.supervisor.get_children = lambda: release.wait(10) and {}
        self.supervisor.start()
        self._tracked_threads.append(self.supervisor)
        self._wait_until(self.supervisor.is_stuck)
        # tearDown() waits for the supervisor, and runs before the cleanups
        release.set()
