"""Conservative crash recovery; terminal evidence is never inferred from file existence."""
import json
import time
from pathlib import Path
from .io import read_json
from .processes import reconcile


def recover(db,clock,workspace,gateway,*,close_stale_pause=False):
    reconcile(db)
    if db.one('SELECT * FROM clock_pauses WHERE end_wall IS NULL'):
        if not close_stale_pause: raise RuntimeError('Unclosed pause: inspect owned processes, then use --close-stale-pause (downtime charged)')
        clock.close_stale_pause()
    for row in db.rows("SELECT * FROM attempts WHERE status IN ('running','uncertain','queued')"):
        evidence=Path(row['evidence_dir']); receipt=evidence/'receipt.json'
        if receipt.exists():
            gateway.accept(row['attempt_id'],read_json(receipt)); continue
        # The worker journal binds official output to the exact logical request.
        matches=[]
        for file in (workspace.root/'official').glob('attempt-*.json'):
            item=read_json(file)
            if item['request_id']==row['attempt_id']: matches.append(item['result'])
        if len(matches)==1:
            gateway.accept(row['attempt_id'],matches[0]); continue
        if row['phase']=='official_requesting' or row['status']=='uncertain':
            db.execute("UPDATE attempts SET status='uncertain' WHERE attempt_id=?",(row['attempt_id'],))
        elif row['status']=='running':
            db.execute("UPDATE attempts SET status='interrupted',finished_at=? WHERE attempt_id=?",(time.time(),row['attempt_id']))
    db.execute("UPDATE steps SET status='interrupted',finished_at=? WHERE status='running'",(time.time(),))
    db.execute("UPDATE steps SET status='completed' WHERE status='interrupted' AND EXISTS (SELECT 1 FROM attempts WHERE attempts.step_id=steps.step_id AND attempts.status='succeeded')")
    db.execute("UPDATE agent_runs SET status='interrupted',finished_at=? WHERE status='running'",(time.time(),))
    if db.one("SELECT * FROM attempts WHERE status='uncertain'"):
        raise RuntimeError('Unconfirmed official request remains; inspect evidence. No automatic rescoring allowed.')
    workspace.refresh()
