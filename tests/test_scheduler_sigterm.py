"""``scheduler.sigterm_handler`` (#2350): a SIGTERM stops the scheduler, waits for its worker and exits 0 with no
traceback, also when it lands while the interpreter is already exiting (inside ``threading._shutdown``, or a second
SIGTERM: tini -g and the split supervisor each send one). Each traceback mailed the production-error alert
(``prod_errors``, terraform/global/monitoring.tf). Run in a child process, since the signal ends the process."""
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PRELUDE = textwrap.dedent('''
    import atexit, signal, sys, threading, time
    sys.path.insert(0, {terminal!r})
    sys.path.insert(0, {root!r})
    import scheduler
    stop = threading.Event()
    worker = threading.Thread(target=stop.wait, daemon=True, name='scheduler')
    worker.start()
    signal.signal(signal.SIGTERM, scheduler.sigterm_handler(stop, worker))
    atexit.register(lambda: print('stop set:', stop.is_set(), 'worker alive:', worker.is_alive(), flush=True))

    def late(pause):
        """A non-daemon thread, so main's end waits for it in threading._shutdown; it sends SIGTERM from there."""
        time.sleep(pause)
        signal.raise_signal(signal.SIGTERM)

''').format(terminal=str(ROOT / 'terminal'), root=str(ROOT))


def run(body):
    env = {k: v for k, v in os.environ.items() if not k.startswith('ALPACA')}
    return subprocess.run([sys.executable, '-c', PRELUDE + textwrap.dedent(body)], capture_output=True, text=True,
                          timeout=60, env=env, cwd=ROOT)


class Sigterm(unittest.TestCase):
    def assertCleanExit(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn('Traceback', proc.stderr)
        self.assertNotIn('Exception ignored', proc.stderr)
        self.assertIn('stop set: True worker alive: False', proc.stdout)

    def test_a_sigterm_inside_threading_shutdown_exits_without_a_traceback(self):
        """Main has returned: the signal lands while the interpreter joins the remaining threads."""
        self.assertCleanExit(run('''
            threading.Thread(target=late, args=(0.5,)).start()
            print('main returns', flush=True)
        '''))

    def test_a_sigterm_in_the_main_loop_then_a_second_one_exits_without_a_traceback(self):
        """The trader's main loop (``while not stop.wait(...)``, a short wait: Windows runs a handler only between waits)
        ends on the first SIGTERM by SystemExit(0); the supervisor's own SIGTERM lands once main has returned."""
        self.assertCleanExit(run('''
            threading.Thread(target=late, args=(1.0,)).start()
            threading.Timer(0.3, signal.raise_signal, args=(signal.SIGTERM,)).start()
            try:
                while not stop.wait(0.1):
                    pass
            except SystemExit as e:
                print('first SIGTERM: SystemExit', e.code, flush=True)
                raise
        '''))


if __name__ == '__main__':
    unittest.main()
