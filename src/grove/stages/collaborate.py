"""Fresh collaboration sessions, persistent branch identity, asynchronous evaluations."""
import time
import hashlib
from .common import parallel


def progress(ctx,bid):
    folder=ctx.ws.branch(bid); digest=hashlib.sha256()
    names=ctx.ws.git(folder,'ls-files','--cached','--others','--exclude-standard','-z').split('\0')
    for name in sorted(set(names)-{'','NOTES.md','REVIEW.md','CONVERGED.md','METHOD.md'}):
        file=folder/name
        if file.is_file() and not file.is_symlink():
            digest.update(name.encode()+b'\0')
            with file.open('rb') as f:
                for chunk in iter(lambda:f.read(1024*1024),b''): digest.update(chunk)
    attempts=ctx.db.rows('SELECT attempt_id,status FROM attempts WHERE branch_id=? ORDER BY attempt_id',(bid,))
    return digest.hexdigest(),attempts


def run(ctx):
    finalists=ctx.db.rows("SELECT * FROM branches WHERE status='finalist' ORDER BY branch_id")
    if len(finalists)!=ctx.c['strategy']['final_keep']: raise RuntimeError('Incorrect collaboration starting set')
    deadline=ctx.db.deadline('collab_deadline',ctx.clock.now(),ctx.c['budget']['collab_seconds'],ctx.clock.total_deadline)
    pairs=list(zip(finalists,ctx.slots['collab']))
    promoted=[]
    for branch,cpus in pairs:
        best=ctx.db.one('SELECT * FROM attempts WHERE attempt_id=?',(branch['selected_attempt_id'],))
        ctx.ws.promote(branch['branch_id'],best)
        promoted.append((branch,best,cpus))
    if ctx.c['strategy'].get('verify_screening_best_at_collab_start') and promoted and ctx.clock.remaining(deadline)>0:
        sign=1 if ctx.adapter.direction=='maximize' else -1
        champ,best,cpus=max(promoted,key=lambda x:sign*(x[1]['score'] if x[1] and x[1]['score'] is not None else float('-inf')))
        bid=champ['branch_id']
        already=ctx.db.one("SELECT attempt_id FROM attempts WHERE branch_id=? AND status='succeeded' AND independently_executed=1 LIMIT 1",(bid,))
        req_id=f"collab-verify-{bid}-{best['attempt_id'][:16]}"
        if not already and not ctx.db.one('SELECT attempt_id FROM attempts WHERE request_id=?',(req_id,)):
            step_id=ctx.db.new_step(bid,'verify',f'collab/verify/{bid}')
            ctx.db.execute("UPDATE steps SET status='running',started_at=COALESCE(started_at,?) WHERE step_id=?",(time.time(),step_id))
            env=ctx.gateway.issue(bid,step_id,'collaborate',deadline,cpus)
            try:
                ctx.gateway.submit(ctx.gateway.tokens[env['GROVE_EVAL_TOKEN']],
                    {'request_id':req_id,'summary':f"Auto-verify promoted screening best ({best['attempt_id'][:8]})"})
                ctx.db.execute("UPDATE steps SET status='completed',finished_at=? WHERE step_id=?",(time.time(),step_id))
            except Exception as exc:
                ctx.db.execute("UPDATE steps SET status='failed',error_summary=?,finished_at=? WHERE step_id=?",(str(exc),time.time(),step_id))
            finally:
                ctx.gateway.revoke(env['GROVE_EVAL_TOKEN'])
    def worker(item):
        branch,cpus=item; bid=branch['branch_id']; folder=ctx.ws.branch(bid)
        role='collaborate/'+bid
        idle_key='collaborate/'+bid+'/idle_rounds'
        marker=folder/'CONVERGED.md'
        while ctx.clock.remaining(deadline)>0:
            ctx.ws.refresh()
            verified=ctx.db.one("""SELECT attempt_id FROM attempts WHERE branch_id=? AND stage='collaborate'
                AND status='succeeded' AND independently_executed=1 LIMIT 1""",(bid,))
            if not ctx.gateway.pending(bid):
                if marker.is_file():
                    if verified:
                        ctx.db.put(role+'/stop_reason','converged')
                        return
                    marker.unlink()
                if ctx.db.get(idle_key,0)>=2:
                    ctx.db.put(role+'/stop_reason','no_progress' if verified else 'no_progress_unverified')
                    return
            before=progress(ctx,bid)
            previous=ctx.db.one("SELECT * FROM steps WHERE branch_id=? AND stage='collaborate'",(bid,))
            instruction=('Continue useful work or write CONVERGED.md when done.' if verified else
                'CONVERGED.md cannot end collaboration yet. No successful independently executed collaboration submission. '
                'Run grove-submit -m "verify" and check for success before declaring convergence.')
            continuation=(f'Continue the same collaboration session for {bid}; do not restart. New evaluation feedback: /workspace/.grove/evals/.\n'
                f'Remaining execution budget for this turn: {int(ctx.clock.remaining(deadline))} seconds. {instruction} Existing protocol and lineage rules still apply.'
                if previous else None)
            step_id=ctx.db.new_step(bid,'collaborate')
            env=ctx.gateway.issue(bid,step_id,'collaborate',deadline,cpus)
            def started():
                ctx.db.execute("UPDATE steps SET status='running',started_at=COALESCE(started_at,?) WHERE step_id=?",(time.time(),step_id))
            state,error='completed',None
            try:
                ctx.call(role,folder,'collaborate',{'BRANCH':bid,'CPUS':len(cpus),
                    'LINEAGE':ctx.c['strategy']['lineage_mode']},deadline,continuation=continuation,cpus=cpus,branch=bid,env=env,on_start=started,
                    mounts=[(ctx.root/'views'/bid,'/workspace/.grove','ro'),
                            (ctx.ws.shared/'notes'/bid,f'/shared/notes/{bid}','rw')])
            except TimeoutError: state='timed_out'; error='Collaboration deadline reached'
            except Exception as exc: state='failed'; error=str(exc)
            finally:
                ctx.gateway.revoke(env['GROVE_EVAL_TOKEN'])
                ctx.db.execute('UPDATE steps SET status=?,error_summary=?,finished_at=? WHERE step_id=?',
                                (state,error,time.time(),step_id))
            ctx.gateway.wait(bid)
            if ctx.db.one("SELECT * FROM attempts WHERE status='uncertain'"): raise RuntimeError('Official result needs reconciliation')
            ctx.db.execute("UPDATE attempts SET feedback_read=1 WHERE branch_id=? AND status IN ('succeeded','failed')",(bid,))
            if state=='failed': raise RuntimeError(error)
            if state=='timed_out': break
            idle=ctx.db.get(idle_key,0)+1 if before==progress(ctx,bid) and not ctx.gateway.pending(bid) else 0
            ctx.db.put(idle_key,idle)
        ctx.ws.refresh()
    parallel(list(zip(finalists,ctx.slots['collab'])),len(finalists),worker)
    ctx.gateway.wait()
    ctx.db.put('pipeline_completed',True)
    ctx.db.put('stage','finalize')
