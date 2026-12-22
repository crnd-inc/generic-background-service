import contextlib
import os
import signal
import subprocess
import sys
import threading
import unittest

from odoo.tests.common import BaseCase
from odoo.tools import config

SERVER_SCRIPT = os.path.join(os.path.dirname(__file__), 'prefork_server.py')


@unittest.skipUnless(
    sys.platform.startswith('linux'),
    "Reads /proc to tell whether a process is gone: Linux only")
class TestPreforkRestart(BaseCase):

    def test_process_with_a_hung_child_is_replaced(self):
        """ Odoo's prefork server gets rid of a hung child worker: the
            service's process exits, and a new one runs all children again.
        """
        server = subprocess.Popen(
            [sys.executable, SERVER_SCRIPT, config['addons_path']],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            # Own process group, to kill the server with its workers
            start_new_session=True)

        def kill():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(server.pid, signal.SIGKILL)

        # Without a restart the output has no end: the kill ends it
        timer = threading.Timer(30, kill)
        timer.start()
        output = []
        pids = {'healthy': [], 'hung': []}
        try:
            for line in server.stdout:
                output.append(line)
                if line.startswith('started '):
                    _started, key, pid = line.split()
                    pids[key].append(int(pid))
                if min(map(len, pids.values())) == 2:
                    break
        finally:
            timer.cancel()
            first_is_gone = not (
                pids['hung'] and os.path.exists('/proc/%s' % pids['hung'][0]))
            kill()
            server.wait()
            server.stdout.close()

        self.assertEqual(
            [len(pids['healthy']), len(pids['hung'])], [2, 2],
            ''.join(output))
        self.assertEqual(pids['healthy'], pids['hung'])
        self.assertNotEqual(pids['hung'][0], pids['hung'][1])
        self.assertTrue(first_is_gone)
