from unittest.mock import patch

from odoo.tests.common import TransactionCase
from odoo import exceptions
from odoo.addons.generic_task_queue.service.task_type import (
    AbstractTaskType, ChildResult)

from .common import record_on_failure

# Logger the hook runner uses when it swallows a hook error.
_HOOK_LOGGER = 'odoo.addons.generic_task_queue.models.generic_task_queue_task'


class TestWaitingState(TransactionCase):
    """Test the 'waiting' state for parent tasks that spawn children."""

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']
        self.Worker = self.env['generic.task.queue.worker']
        self.worker = self.Worker.create({
            'uuid': 'parent-child-worker',
            'service_name': 'test.service',
            'state': 'active',
        })

    def test_running_to_waiting_transition(self):
        """running → waiting should be a valid transition."""
        task = self.Task.create_task(
            'test.task.type.noop', name='Parent')
        task.sudo().action_assign(self.worker)
        task.sudo().action_start()
        task.sudo().action_wait_children()
        self.assertEqual(task.state, 'waiting')

    def test_waiting_to_done_transition(self):
        """waiting → done should be valid (all children done)."""
        task = self.Task.create_task(
            'test.task.type.noop', name='Parent')
        task.sudo().action_assign(self.worker)
        task.sudo().action_start()
        task.sudo().action_wait_children()
        task.sudo().action_done({'aggregated': True})
        self.assertEqual(task.state, 'done')

    def test_waiting_to_failed_transition(self):
        """waiting → failed should be valid (child failed)."""
        task = self.Task.create_task(
            'test.task.type.noop', name='Parent')
        task.sudo().action_assign(self.worker)
        task.sudo().action_start()
        task.sudo().action_wait_children()
        task.sudo().action_fail('Child failed')
        self.assertEqual(task.state, 'failed')

    def test_waiting_to_cancelled_transition(self):
        """waiting → cancelled should be valid."""
        task = self.Task.create_task(
            'test.task.type.noop', name='Parent')
        task.sudo().action_assign(self.worker)
        task.sudo().action_start()
        task.sudo().action_wait_children()
        task.action_cancel()
        self.assertEqual(task.state, 'cancelled')

    def test_pending_to_waiting_invalid(self):
        """pending → waiting should NOT be valid."""
        task = self.Task.create_task(
            'test.task.type.noop', name='Bad')
        with self.assertRaises(exceptions.ValidationError):
            task.sudo().action_wait_children()


class TestCreateChildren(TransactionCase):
    """Test the create_children() convenience method."""

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']

    def test_create_children_basic(self):
        """create_children should create tasks with parent_id set."""
        parent = self.Task.create_task(
            'test.task.type.noop', name='Parent')

        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'key': 'val1'}, {'key': 'val2'}, {'key': 'val3'}],
        )
        self.assertEqual(len(children), 3)
        for child in children:
            self.assertEqual(child.parent_id, parent)
            self.assertEqual(child.state, 'pending')
            self.assertEqual(child.type_code, 'test.task.type.noop')
        self.assertEqual(children[0].task_params, {'key': 'val1'})

    def test_create_children_inherits_channel(self):
        """Children should inherit channel from parent by default."""
        parent = self.Task.create_task(
            'test.task.type.noop', name='Parent',
            channel='heavy')

        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'data': 1}],
        )
        self.assertEqual(children[0].channel, 'heavy')

    def test_create_children_custom_vals(self):
        """Common vals should be applied to all children."""
        parent = self.Task.create_task(
            'test.task.type.noop', name='Parent')

        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'data': 1}, {'data': 2}],
            priority=1,
            channel='custom',
        )
        for child in children:
            self.assertEqual(child.priority, 1)
            self.assertEqual(child.channel, 'custom')

    def test_create_children_names(self):
        """Children should have auto-generated names."""
        parent = self.Task.create_task(
            'test.task.type.noop', name='My Batch')

        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'a': 1}, {'b': 2}],
        )
        self.assertIn('My Batch', children[0].name)

    def test_create_children_inherits_retry_defaults_from_task_type(self):
        """Children inherit their task type's _retry_policy / _max_retries
        (mirrors create_task), instead of silently falling back to the
        no_retry / max_retries=0 field defaults."""
        from odoo.addons.generic_task_queue.service.task_type_registry import (
            TaskTypeRegistry,
        )
        cls = TaskTypeRegistry().get_task_type('test.task.type.noop')
        orig_policy, orig_max = cls._retry_policy, cls._max_retries
        cls._retry_policy, cls._max_retries = 'retry_any', 4
        try:
            parent = self.Task.create_task('test.task.type.noop', name='P')
            children = self.Task.create_children(
                parent, type_code='test.task.type.noop',
                params_list=[{'i': 1}],
            )
        finally:
            cls._retry_policy, cls._max_retries = orig_policy, orig_max

        self.assertEqual(children[0].retry_policy, 'retry_any')
        self.assertEqual(children[0].max_retries, 4)

    def test_create_children_explicit_retry_overrides_task_type(self):
        """An explicit retry override on the spawn call wins over the task
        type's class default."""
        from odoo.addons.generic_task_queue.service.task_type_registry import (
            TaskTypeRegistry,
        )
        cls = TaskTypeRegistry().get_task_type('test.task.type.noop')
        orig_policy, orig_max = cls._retry_policy, cls._max_retries
        cls._retry_policy, cls._max_retries = 'retry_any', 4
        try:
            parent = self.Task.create_task('test.task.type.noop', name='P')
            children = self.Task.create_children(
                parent, type_code='test.task.type.noop',
                params_list=[{'i': 1}],
                retry_policy='no_retry', max_retries=0,
            )
        finally:
            cls._retry_policy, cls._max_retries = orig_policy, orig_max

        self.assertEqual(children[0].retry_policy, 'no_retry')
        self.assertEqual(children[0].max_retries, 0)

    def test_create_children_normalizes_deprecated_type_default(self):
        """A deprecated retry_policy alias declared as a task type default is
        normalized to its canonical name before reaching the Selection field
        (parity with create_tasks); otherwise create() would reject it."""
        from odoo.addons.generic_task_queue.service.task_type_registry import (
            TaskTypeRegistry,
        )
        cls = TaskTypeRegistry().get_task_type('test.task.type.noop')
        orig_policy = cls._retry_policy
        cls._retry_policy = 'retriable'   # deprecated alias → 'retry_any'
        try:
            parent = self.Task.create_task('test.task.type.noop', name='P')
            children = self.Task.create_children(
                parent, type_code='test.task.type.noop',
                params_list=[{'i': 1}],
            )
        finally:
            cls._retry_policy = orig_policy

        self.assertEqual(children[0].retry_policy, 'retry_any')


class TestParentWaitsForChildren(TransactionCase):
    """Test the worker logic that completes waiting parents."""

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']
        self.Worker = self.env['generic.task.queue.worker']
        self.worker = self.Worker.create({
            'uuid': 'waiting-test-worker',
            'service_name': 'test.service',
            'state': 'active',
        })

    def _make_waiting_parent_with_children(self, n_children=3):
        """Helper: create a waiting parent with n pending children."""
        parent = self.Task.create_task(
            'test.task.type.noop', name='Waiting Parent')
        parent.sudo().action_assign(self.worker)
        parent.sudo().action_start()

        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'idx': i} for i in range(n_children)],
        )
        parent.sudo().action_wait_children()
        return parent, children

    def test_parent_stays_waiting_while_children_pending(self):
        """Parent should stay in 'waiting' while children
        are still pending/running."""
        parent, children = self._make_waiting_parent_with_children(3)

        # Complete only 2 of 3
        for child in children[:2]:
            child.sudo().action_assign(self.worker)
            child.sudo().action_start()
            child.sudo().action_done({'ok': True})

        # Parent should still be waiting
        self.assertEqual(parent.state, 'waiting')

    def test_parent_completes_when_all_children_done(self):
        """Parent should transition to done when ALL children
        are done."""
        parent, children = self._make_waiting_parent_with_children(2)

        for child in children:
            child.sudo().action_assign(self.worker)
            child.sudo().action_start()
            child.sudo().action_done({'ok': True})

        # Check if parent should complete
        # (this is what the worker would call)
        parent.sudo()._check_waiting_parent()

        self.assertEqual(parent.state, 'done')

    def _raising_parent_ready_to_finalize(self, raise_kind='error'):
        """Create a 'raising.on.all.done' parent, run execute() so it spawns
        one child and waits, then complete the child. The parent is left
        'waiting' and ready for _check_waiting_parent (which runs the hook)."""
        from odoo.addons.generic_task_queue.service.task_type_registry \
            import TaskTypeRegistry
        parent = self.Task.create_task(
            'test.task.type.raising.on.all.done', name='Raising Parent',
            params={'raise_kind': raise_kind})
        parent.sudo().action_assign(self.worker)
        parent.sudo().action_start()
        TaskTypeRegistry().get_task_type(
            'test.task.type.raising.on.all.done')().execute(
                self.env, parent.sudo())
        self.assertEqual(parent.state, 'waiting')

        child = parent.child_ids
        child.sudo().action_assign(self.worker)
        child.sudo().action_start()
        child.sudo().action_done({'ok': True})
        return parent

    def test_parent_fails_when_on_all_children_done_raises(self):
        """A genuine error in the round-boundary hook must FAIL the parent,
        not silently complete it as 'done' (which would drop the remaining
        work)."""
        parent = self._raising_parent_ready_to_finalize('error')
        with self.assertLogs(_HOOK_LOGGER, level='ERROR'):
            parent.sudo()._check_waiting_parent()
        self.assertEqual(parent.state, 'failed')
        self.assertIn('on_all_children_done failed', parent.task_error or '')

    def test_on_failure_runs_when_on_all_children_done_raises(self):
        """Failing a parent from its round-boundary hook runs on_failure,
        like every other path to 'failed'."""
        from ..service.test_task_types import TestTaskTypeRaisingOnAllDone
        parent = self._raising_parent_ready_to_finalize('error')
        seen = record_on_failure(self, TestTaskTypeRaisingOnAllDone)
        with self.assertLogs(_HOOK_LOGGER, level='ERROR'):
            parent.sudo()._check_waiting_parent()
        self.assertEqual(parent.state, 'failed')
        self.assertEqual(seen, [RuntimeError])

    def test_transient_error_in_on_all_children_done_keeps_waiting(self):
        """A transient DB error in the hook must NOT fail the parent: it is
        re-raised (for the poll loop to roll back and retry) and the parent
        stays 'waiting'."""
        import psycopg2.errors
        parent = self._raising_parent_ready_to_finalize('transient')
        with self.assertRaises(psycopg2.errors.SerializationFailure):
            parent.sudo()._check_waiting_parent()
        parent.invalidate_recordset(['state'])
        self.assertEqual(parent.state, 'waiting')

    def test_retry_task_in_on_all_children_done_fails_parent(self):
        """RetryTask from the hook fails the parent and runs on_failure.
        Leaving it 'waiting' would re-run the hook every poll cycle forever:
        a waiting parent has no retry budget to count the attempts against."""
        from odoo.addons.generic_task_queue.exceptions import RetryTask
        from ..service.test_task_types import TestTaskTypeRaisingOnAllDone
        parent = self._raising_parent_ready_to_finalize('retry')
        seen = record_on_failure(self, TestTaskTypeRaisingOnAllDone)
        with self.assertLogs(_HOOK_LOGGER, level='ERROR'):
            parent.sudo()._check_waiting_parent()
        self.assertEqual(parent.state, 'failed')
        self.assertEqual(seen, [RetryTask])

    def test_parent_fails_when_child_fails_permanently(self):
        """If a child fails and can't retry, parent should fail."""
        parent, children = self._make_waiting_parent_with_children(2)

        # Child 0 done
        children[0].sudo().action_assign(self.worker)
        children[0].sudo().action_start()
        children[0].sudo().action_done({'ok': True})

        # Child 1 fails with no retries
        children[1].retry_policy = 'no_retry'
        children[1].sudo().action_assign(self.worker)
        children[1].sudo().action_start()
        children[1].sudo().action_fail('permanent error')

        parent.sudo()._check_waiting_parent()
        self.assertEqual(parent.state, 'failed')

    def test_parent_stays_waiting_when_retriable_child_has_retries(self):
        """Parent stays 'waiting' when a retriable child failed
        but still has retry attempts remaining (retry_count < max_retries)."""
        parent, children = self._make_waiting_parent_with_children(2)

        children[0].sudo().action_assign(self.worker)
        children[0].sudo().action_start()
        children[0].sudo().action_done({'ok': True})

        # Child 1 is retriable with retries left
        children[1].sudo().write({
            'retry_policy': 'retry_any',
            'max_retries': 3,
            'retry_count': 0,
        })
        children[1].sudo().action_assign(self.worker)
        children[1].sudo().action_start()
        children[1].sudo().action_fail('transient error')
        # retry_count=0 < max_retries=3 → still retriable, parent should wait

        parent.sudo()._check_waiting_parent()
        self.assertEqual(parent.state, 'waiting')

    def test_parent_fails_when_retriable_child_exhausts_retries(self):
        """Parent fails when a retriable child has used all retry attempts
        (retry_count >= max_retries)."""
        parent, children = self._make_waiting_parent_with_children(2)

        children[0].sudo().action_assign(self.worker)
        children[0].sudo().action_start()
        children[0].sudo().action_done({'ok': True})

        # Child 1 is retriable but retries are exhausted
        children[1].sudo().write({
            'retry_policy': 'retry_any',
            'max_retries': 2,
            'retry_count': 2,
        })
        children[1].sudo().action_assign(self.worker)
        children[1].sudo().action_start()
        children[1].sudo().action_fail('still failing after retries')
        # retry_count=2 == max_retries=2 → exhausted → parent must fail

        parent.sudo()._check_waiting_parent()
        self.assertEqual(parent.state, 'failed')

    def test_on_failure_hook_fires_when_child_fails(self):
        """When a waiting parent fails because a child failed non-retriably,
        the parent task type's on_failure hook fires with a
        ChildTasksFailedError — so subclasses that finalize external
        bookkeeping in on_failure react to child failures too."""
        from odoo.addons.generic_task_queue.service.task_type_registry import (
            TaskTypeRegistry,
        )
        from odoo.addons.generic_task_queue.exceptions import (
            ChildTasksFailedError,
        )

        parent, children = self._make_waiting_parent_with_children(1)
        children[0].retry_policy = 'no_retry'
        children[0].sudo().action_assign(self.worker)
        children[0].sudo().action_start()
        children[0].sudo().action_fail('permanent error')

        cls = TaskTypeRegistry().get_task_type('test.task.type.noop')
        with patch.object(cls, 'on_failure') as mock_failure:
            parent.sudo()._check_waiting_parent()

        self.assertEqual(parent.state, 'failed')
        mock_failure.assert_called_once()
        exc = mock_failure.call_args.args[2]
        self.assertIsInstance(exc, ChildTasksFailedError)
        self.assertIn(children[0], exc.failed_children)


class TestTaskErrorData(TransactionCase):
    """Test the task_error_data JSON field."""

    def test_error_data_field_exists(self):
        """task_error_data should be a Json field."""
        Task = self.env['generic.task.queue.task']
        task = Task.create_task(
            'test.task.type.noop', name='Error data test')
        # Should be empty by default
        self.assertFalse(task.task_error_data)

    def test_error_data_stores_structured_errors(self):
        """task_error_data should store structured error info."""
        Task = self.env['generic.task.queue.task']
        Worker = self.env['generic.task.queue.worker']
        worker = Worker.create({
            'uuid': 'err-data-worker',
            'service_name': 'test.service',
            'state': 'active',
        })
        task = Task.create_task(
            'test.task.type.noop', name='Structured error')
        task.sudo().action_assign(worker)
        task.sudo().action_start()

        error_data = {
            'errors': [
                {'record_id': 1, 'msg': 'not found'},
                {'record_id': 2, 'msg': 'access denied'},
            ],
        }
        task.sudo().action_fail('2 errors occurred',
                                error_data=error_data)
        self.assertEqual(task.task_error_data, error_data)
        self.assertEqual(task.task_error, '2 errors occurred')


class TestTrackProgress(TransactionCase):
    """Test the _track_progress flag on AbstractTaskType.

    update_progress() is patched throughout: it opens a second DB cursor
    that would deadlock against the row lock held by the test transaction.
    We test the *value* passed to update_progress, not the DB side-effect.
    """

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']
        self.worker = self.env['generic.task.queue.worker'].create({
            'uuid': 'track-progress-worker',
            'service_name': 'test.service',
            'state': 'active',
        })

    def _make_task_type(self, track_progress):
        class _TrackType(AbstractTaskType):
            _name = None  # not registered — unit test only
            _track_progress = track_progress

            def execute(self, env, task):
                return {}

        return _TrackType()

    def _make_waiting_parent(self, n_children):
        parent = self.Task.create_task(
            'test.task.type.noop', name='Progress Parent')
        parent.sudo().action_assign(self.worker)
        parent.sudo().action_start()
        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'idx': i} for i in range(n_children)],
        )
        parent.sudo().action_wait_children()
        return parent, children

    def test_track_progress_advances_on_each_child(self):
        """update_progress should be called with increasing value per child."""
        parent, children = self._make_waiting_parent(4)
        task_type = self._make_task_type(track_progress=True)

        for i, child in enumerate(children):
            child.sudo().action_assign(self.worker)
            child.sudo().action_start()
            child.sudo().action_done({})
            with patch.object(
                parent.__class__, 'update_progress'
            ) as mock_update:
                task_type.on_child_done(self.env, parent, child)
            expected = int((i + 1) * 100 / 4)
            mock_update.assert_called_once_with(expected)

    def test_track_progress_false_skips_update(self):
        """on_child_done should not call update_progress when flag is False."""
        parent, children = self._make_waiting_parent(2)
        task_type = self._make_task_type(track_progress=False)

        child = children[0]
        child.sudo().action_assign(self.worker)
        child.sudo().action_start()
        child.sudo().action_done({})
        with patch.object(
            parent.__class__, 'update_progress'
        ) as mock_update:
            task_type.on_child_done(self.env, parent, child)
        mock_update.assert_not_called()

    def test_track_progress_counts_failed_children(self):
        """Failed children count toward progress (batch has advanced)."""
        parent, children = self._make_waiting_parent(2)
        task_type = self._make_task_type(track_progress=True)

        child = children[0]
        child.sudo().action_assign(self.worker)
        child.sudo().action_start()
        child.sudo().action_fail('boom')
        with patch.object(
            parent.__class__, 'update_progress'
        ) as mock_update:
            task_type.on_child_done(self.env, parent, child)
        mock_update.assert_called_once_with(50)

    def test_track_progress_does_not_load_children(self):
        """Progress is counted without loading the children's rows: it runs
        once per finished child, so loading them is quadratic per wave."""
        parent, children = self._make_waiting_parent(2)
        task_type = self._make_task_type(track_progress=True)

        child = children[0]
        child.sudo().action_assign(self.worker)
        child.sudo().action_start()
        child.sudo().action_done({})
        self.env.invalidate_all()
        with patch.object(
            parent.__class__, 'update_progress'
        ) as mock_update:
            task_type.on_child_done(self.env, parent, child)
        mock_update.assert_called_once_with(50)

        params_field = self.Task._fields['task_params']
        self.assertFalse([
            c for c in children
            if self.env.cache.contains(c, params_field)])

    def test_batch_parent_uses_track_progress(self):
        """TestTaskTypeBatchParent uses _track_progress flag."""
        from ..service.test_task_types import TestTaskTypeBatchParent
        self.assertTrue(TestTaskTypeBatchParent._track_progress)


class TestIterChildResults(TransactionCase):
    """Test AbstractTaskType.iter_child_results()."""

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']
        self.worker = self.env['generic.task.queue.worker'].create({
            'uuid': 'iter-results-worker',
            'service_name': 'test.service',
            'state': 'active',
        })

        class _SimpleType(AbstractTaskType):
            _name = None

            def execute(self, env, task):
                return {}

        self.task_type = _SimpleType()

    def _make_children(self, states_and_results):
        """Create a waiting parent whose children are in given states.

        states_and_results: list of
            ('done'|'failed'|'cancelled', result_or_error)
        """
        parent = self.Task.create_task(
            'test.task.type.noop', name='Iter Parent')
        parent.sudo().action_assign(self.worker)
        parent.sudo().action_start()
        children = self.Task.create_children(
            parent, type_code='test.task.type.noop',
            params_list=[{'idx': i} for i in range(len(states_and_results))],
        )
        parent.sudo().action_wait_children()

        for child, (state, payload) in zip(children, states_and_results):
            child.sudo().action_assign(self.worker)
            child.sudo().action_start()
            if state == 'done':
                child.sudo().action_done(payload)
            elif state == 'failed':
                child.sudo().action_fail(payload)
            elif state == 'cancelled':
                child.action_cancel()

        return parent

    def test_iter_yields_child_result_namedtuples(self):
        """iter_child_results should yield ChildResult instances."""
        parent = self._make_children([('done', {'x': 1})])
        results = list(self.task_type.iter_child_results(parent))
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], ChildResult)

    def test_done_child_has_result_and_no_error(self):
        parent = self._make_children([('done', {'value': 42})])
        cr = list(self.task_type.iter_child_results(parent))[0]
        self.assertEqual(cr.state, 'done')
        self.assertEqual(cr.result, {'value': 42})
        self.assertIsNone(cr.error)

    def test_failed_child_has_error_and_no_result(self):
        parent = self._make_children([('failed', 'something broke')])
        cr = list(self.task_type.iter_child_results(parent))[0]
        self.assertEqual(cr.state, 'failed')
        self.assertIsNone(cr.result)
        self.assertEqual(cr.error, 'something broke')

    def test_cancelled_child_has_neither(self):
        parent = self._make_children([('cancelled', None)])
        cr = list(self.task_type.iter_child_results(parent))[0]
        self.assertEqual(cr.state, 'cancelled')
        self.assertIsNone(cr.result)
        self.assertIsNone(cr.error)

    def test_mixed_children(self):
        """iter_child_results should handle mixed terminal states."""
        parent = self._make_children([
            ('done', {'ids': [1, 2]}),
            ('failed', 'timeout'),
            ('cancelled', None),
        ])
        results = list(self.task_type.iter_child_results(parent))
        self.assertEqual(len(results), 3)
        states = [cr.state for cr in results]
        self.assertIn('done', states)
        self.assertIn('failed', states)
        self.assertIn('cancelled', states)

    def test_task_type_field_points_to_record(self):
        """ChildResult.task should be the child task record."""
        parent = self._make_children([('done', {})])
        cr = list(self.task_type.iter_child_results(parent))[0]
        self.assertEqual(cr.task._name, 'generic.task.queue.task')
        self.assertEqual(cr.task.parent_id, parent)


class TestPropagateProgress(TransactionCase):
    """Test the _propagate_progress flag on AbstractTaskType.

    _propagate_progress_upward is patched throughout: it opens a second
    DB cursor that cannot see uncommitted test rows.  We verify that
    update_progress() invokes it with the correct parent_id, and trust
    the SQL logic via code review + pre-commit checks.
    """

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']

    def _make_parent_and_child(self, child_type_code):
        parent = self.Task.create_task(
            'test.task.type.noop', name='Root')
        child = self.Task.create_children(
            parent, type_code=child_type_code, params_list=[{}])[0]
        return parent, child

    def test_propagate_progress_default_false(self):
        """_propagate_progress should default to False on AbstractTaskType."""
        self.assertFalse(AbstractTaskType._propagate_progress)

    def test_propagating_child_type_has_flag_true(self):
        """TestTaskTypePropagatingChild has _propagate_progress=True."""
        from ..service.test_task_types import (
            TestTaskTypePropagatingChild)
        self.assertTrue(TestTaskTypePropagatingChild._propagate_progress)

    def test_propagating_child_type_synced_to_db(self):
        """propagate_progress flag should be synced to the DB type record."""
        tt = self.env['generic.task.queue.task.type'].search([
            ('code', '=', 'test.task.type.propagating.child'),
        ], limit=1)
        self.assertTrue(tt.propagate_progress)

    def test_non_propagating_type_synced_to_db(self):
        """Non-propagating types have propagate_progress=False in DB."""
        tt = self.env['generic.task.queue.task.type'].search([
            ('code', '=', 'test.task.type.noop'),
        ], limit=1)
        self.assertFalse(tt.propagate_progress)

    def test_propagate_calls_upward_when_flag_set(self):
        """update_progress should call _propagate_progress_upward
        when the task type has propagate_progress=True."""
        parent, child = self._make_parent_and_child(
            'test.task.type.propagating.child')

        with patch.object(
            child.__class__, '_propagate_progress_upward'
        ) as mock_propagate:
            child.update_progress(50)

        mock_propagate.assert_called_once()
        # Third positional arg is parent_id
        call_args = mock_propagate.call_args[0]
        self.assertEqual(call_args[-1], parent.id)

    def test_propagate_not_called_when_flag_false(self):
        """update_progress should NOT call _propagate_progress_upward
        for non-propagating task types."""
        parent, child = self._make_parent_and_child('test.task.type.noop')

        with patch.object(
            child.__class__, '_propagate_progress_upward'
        ) as mock_propagate:
            child.update_progress(50)

        mock_propagate.assert_not_called()

    def test_propagate_not_called_without_parent(self):
        """update_progress should NOT propagate for root tasks
        (no parent_id) even if type has the flag."""
        root = self.Task.create_task(
            'test.task.type.propagating.child', name='Root')

        with patch.object(
            root.__class__, '_propagate_progress_upward'
        ) as mock_propagate:
            root.update_progress(50)

        mock_propagate.assert_not_called()


class TestRunTaskTypeHook(TransactionCase):
    """The shared _run_task_type_hook runner: creator identity, recordset
    rebinding, savepoint isolation, error swallowing and instance reuse."""

    def setUp(self):
        super().setUp()
        self.Task = self.env['generic.task.queue.task']
        self.creator = self.env['res.users'].create({
            'name': 'Hook Creator',
            'login': 'hook_creator',
            'groups_id': [(6, 0, [self.env.ref('base.group_user').id])],
        })

    def _task(self, **kw):
        return self.Task.with_user(self.creator).create_task(
            'test.task.type.noop', name='Hooked', **kw)

    def _noop_cls(self):
        from odoo.addons.generic_task_queue.service.task_type_registry import (
            TaskTypeRegistry,
        )
        return TaskTypeRegistry().get_task_type('test.task.type.noop')

    def test_runs_as_creator_and_rebinds_recordset_args(self):
        """The hook runs as the task's creator even when invoked from a
        superuser context, and recordset extra-args are rebound to that env."""
        task = self._task()
        child = self.Task.with_user(self.creator).create_task(
            'test.task.type.noop', name='Child', parent_id=task.id)

        with patch.object(self._noop_cls(), 'on_child_done') as mock_hook:
            # Invoked from the superuser env, as the worker poll loop does.
            task.sudo()._run_task_type_hook(
                'on_child_done', child, savepoint=False)

        mock_hook.assert_called_once()
        env_arg, parent_arg, child_arg = mock_hook.call_args.args
        self.assertEqual(env_arg.uid, self.creator.id)
        self.assertEqual(parent_arg.env.uid, self.creator.id)
        self.assertEqual(child_arg.env.uid, self.creator.id)
        self.assertEqual(parent_arg.id, task.id)
        self.assertEqual(child_arg.id, child.id)

    def test_reuses_provided_task_type_instance(self):
        """A passed task_type instance is reused (no registry lookup);
        non-recordset args pass through and the return value propagates."""
        task = self._task()
        creator_id = self.creator.id

        class _Recorder:
            seen = None

            def on_success(self, env, t, result):
                self.__class__.seen = (env.uid, t.id, result)
                return 'done'

        out = task.sudo()._run_task_type_hook(
            'on_success', {'k': 1}, task_type=_Recorder())

        self.assertEqual(out, 'done')
        self.assertEqual(_Recorder.seen, (creator_id, task.id, {'k': 1}))

    def test_unknown_task_type_is_noop(self):
        """An unregistered task type is a no-op (returns None, no raise)."""
        task = self._task()
        path = ('odoo.addons.generic_task_queue.service.task_type_registry'
                '.TaskTypeRegistry.get_task_type')
        with patch(path, side_effect=KeyError('gone')):
            result = task.sudo()._run_task_type_hook('on_success', None)
        self.assertIsNone(result)

    def test_hook_exception_is_swallowed(self):
        """A hook that raises never propagates — it is logged and returns
        None."""
        task = self._task()
        with patch.object(self._noop_cls(), 'on_success',
                          side_effect=ValueError('boom')):
            with self.assertLogs(_HOOK_LOGGER, level='ERROR'):
                result = task.sudo()._run_task_type_hook('on_success', None)
        self.assertIsNone(result)

    def test_savepoint_rolls_back_hook_writes_on_error(self):
        """With savepoint=True a hook DB write is rolled back when the hook
        then raises, leaving the surrounding transaction usable."""
        task = self._task()

        def _hook(self_tt, env, t, result):
            t.sudo().write({'progress': 42})
            raise ValueError('boom')

        with patch.object(self._noop_cls(), 'on_success', _hook):
            with self.assertLogs(_HOOK_LOGGER, level='ERROR'):
                task.sudo()._run_task_type_hook('on_success', None)

        task.invalidate_recordset(['progress'])
        self.assertEqual(task.progress, 0)
