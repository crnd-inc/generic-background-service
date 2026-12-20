""" Script that runs Odoo's prefork server with a single background service,
    and no HTTP, cron or database. One child worker of the service hangs.

    Prints "started <child key> <process id>" each time a child starts.

    Usage: prefork_server.py <addons path>
"""
import os
import sys
import threading

from odoo.tools import config


def main(addons_path):
    config.parse_config([
        '--config', os.devnull, '--addons-path', addons_path,
        '--workers', '1', '--max-cron-threads', '0', '--no-http'])

    # Addons can be imported only after the addons path is configured
    from odoo.service import server
    from odoo.addons.generic_background_service import (
        AbstractBackgroundServiceChildWorker,
        AbstractBackgroundServiceSupervisor,
        BackgroundService,
    )
    from odoo.addons.generic_background_service.service.background_service \
        import DatabaseProbe

    class Child(AbstractBackgroundServiceChildWorker):
        _run_service_timeout = 0.2

        def on_init(self):
            sys.stdout.write(
                "started %s %s\n" % (self.worker_key, os.getpid()))
            sys.stdout.flush()

        def run_service(self):
            if self.worker_key == 'hung':
                threading.Event().wait()

        def get_sleep_timeout(self):
            return 0.05

    class Supervisor(AbstractBackgroundServiceSupervisor):
        _supervisor_interval = 0.05

        def get_child_class(self):
            return Child

        def get_children(self):
            return {'healthy': {}, 'hung': {}}

    # Registered for the server by its definition
    class Service(BackgroundService):  # pylint: disable=unused-variable
        _name = 'test.prefork.restart.service'
        _die_on_stuck_timeout = 0.2
        _shutdown_timeout = 0.2

        def initialize(self):
            self._beat_timeout = 0.1

        def get_worker_class(self):
            return Supervisor

        def _db_list(self):
            return ['no-database']

        def _check_is_db_active(self, dbname):
            return DatabaseProbe(dbname, True, 'ok')

    server.PreforkServer(None).run([], False)


if __name__ == '__main__':
    main(sys.argv[1])
