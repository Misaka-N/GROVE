"""Durable research clock. Only verified official evaluation pauses are free."""
import contextlib
import os
import signal
import threading
import time
from .processes import family, identity, process_table


class Clock:
    def __init__(self, db, seconds, pause_ack_timeout=15.0):
        self.db = db
        self.pause_ack_timeout = pause_ack_timeout
        self.pause_lock = threading.RLock()
        if db.get('started_wall') is None: db.put('started_wall',time.time())
        self.total_deadline = db.deadline('total_deadline',db.get('started_wall'),seconds,float('inf'))

    def now(self):
        wall = time.time()
        pauses = self.db.rows('SELECT * FROM clock_pauses')
        return wall-sum((p['end_wall'] if p['end_wall'] is not None else wall)-p['start_wall'] for p in pauses)

    def remaining(self, deadline=None):
        return max(0,min(self.total_deadline, deadline if deadline is not None else self.total_deadline)-self.now())

    def elapsed_since_wall(self, stamp):
        now = time.time()
        paused = sum(max(0,min(now,p['end_wall'] or now)-max(stamp,p['start_wall']))
                     for p in self.db.rows('SELECT * FROM clock_pauses'))
        return max(0,now-stamp-paused)

    @contextlib.contextmanager
    def pause(self):
        with self.pause_lock:
            if self.db.one('SELECT * FROM clock_pauses WHERE end_wall IS NULL'):
                raise RuntimeError('Unclosed evaluation pause requires reconciliation')
            stopped = {}
            pause_id = None
            try:
                # Stop descendants too: shell job control can create new process groups.
                stop_deadline=time.monotonic()+self.pause_ack_timeout
                while True:
                    table = process_table()
                    for row in self.db.rows("SELECT * FROM processes WHERE role != 'official'"):
                        if identity(row['pid']) != row['identity']: continue
                        for pid in family(row['pid'],table):
                            token = identity(pid)
                            if token:
                                try: os.kill(pid,signal.SIGSTOP); stopped[pid] = token
                                except ProcessLookupError: pass
                    table = process_table()
                    if all(table.get(pid,(None,'Z'))[1] in ('T','t','Z') for pid in stopped): break
                    if time.monotonic()>=stop_deadline:
                        states={pid:table.get(pid,(None,'Z'))[1] for pid in stopped if table.get(pid,(None,'Z'))[1] not in ('T','t','Z')}
                        raise RuntimeError('pause_ack_timeout: Research processes did not stop; refusing free evaluation time: '+str(states))
                    time.sleep(.02)
                pause_id = self.db.execute('INSERT INTO clock_pauses(start_wall) VALUES(?)',(time.time(),))
                yield
            finally:
                if pause_id is not None:
                    self.db.execute('UPDATE clock_pauses SET end_wall=? WHERE pause_id=?',(time.time(),pause_id))
                for pid, token in stopped.items():
                    if identity(pid) == token:
                        try: os.kill(pid,signal.SIGCONT)
                        except ProcessLookupError: pass

    def close_stale_pause(self):
        # Conservative: downtime is charged, never silently granted as free research.
        self.db.execute('UPDATE clock_pauses SET end_wall=start_wall WHERE end_wall IS NULL')
