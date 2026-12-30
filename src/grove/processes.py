"""Owned process lifecycle only; no memory victim selection or PID guessing."""
import os
import signal
import socket
import subprocess
import time
from pathlib import Path


def identity(pid):
    try:
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return socket.gethostname()+':'+Path('/proc/sys/kernel/random/boot_id').read_text().strip()+':'+stat[19]
    except FileNotFoundError:
        result = subprocess.run(['ps', '-p', str(pid), '-o', 'lstart='], capture_output=True, text=True)
        return socket.gethostname()+':'+result.stdout.strip() if result.stdout.strip() else None


def process_table():
    rows = {}
    if Path('/proc').is_dir():
        for p in Path('/proc').glob('[0-9]*/stat'):
            try:
                fields = p.read_text().rsplit(')',1)[1].split()
                rows[int(p.parent.name)] = (int(fields[1]), fields[0])
            except (OSError, ValueError, IndexError): pass
    else:
        output = subprocess.check_output(['ps','-axo','pid=,ppid=,state='], text=True)
        for line in output.splitlines():
            pid, parent, state = line.split()
            rows[int(pid)] = (int(parent), state[0])
    return rows


def family(root, table=None):
    table = table or process_table()
    owned = {root}
    while True:
        expanded = owned | {pid for pid,(parent,_) in table.items() if parent in owned}
        if expanded == owned: return owned
        owned = expanded


def terminate(pid):
    children = family(pid)
    try: os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError: pass
    for child in children:
        try: os.kill(child, signal.SIGKILL)
        except ProcessLookupError: pass


def reconcile(db):
    for row in db.rows('SELECT * FROM processes'):
        current = identity(row['pid'])
        if current and current != row['identity']:
            raise RuntimeError('Recorded PID belongs to another process or host; inspect before resume')
        if current:
            terminate(row['pid'])
            until = time.monotonic()+5
            while time.monotonic() < until:
                state = process_table().get(row['pid'], (None,None))[1]
                if state in (None,'Z'): break
                time.sleep(.05)
            else: raise RuntimeError('Previous owned process has not exited')
        else:
            # A dead leader does not prove its process group is empty. Do not
            # guess ownership or launch duplicates when descendants remain.
            groups=subprocess.check_output(['ps','-axo','pid=,pgid=,state='],text=True)
            if any(int(parts[1])==row['pid'] and not parts[2].startswith('Z')
                   for line in groups.splitlines() if len(parts:=line.split())==3):
                raise RuntimeError('Recorded process leader is gone but its group remains; reconcile externally before resume')
        db.execute('DELETE FROM processes WHERE pid=?', (row['pid'],))
