import contextlib
import threading
import time
from unittest.mock import Mock, patch

from odoo.tools import mute_logger

from odoo.addons.generic_background_service import (
    AbstractBackgroundServiceChildWorker,
    AbstractBackgroundServiceSupervisor,
)
from odoo.addons.generic_background_service.tests.common import (
    BackgroundServiceTestCase,
)

WORKER_LOGGER = (
    'odoo.addons.generic_background_service.service'
    '.background_service_worker')


class IdleChild(AbstractBackgroundServiceChildWorker):
    """ Child that idles until told to stop.

        Params: ``fail_on_init`` makes on_init() raise, ``stuck`` makes
        is_stuck() true.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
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
        return bool(self._worker_params.get('stuck'))

    def on_shutdown(self):
        self.may_stop.wait(5)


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
        with patch.object(
                StaticSupervisor, '_get_registry',
                return_value=registry) as get_registry:
            with child.with_env() as env:
                self.assertIs(env.cr, self.env.cr)
        get_registry.assert_called_once_with()
