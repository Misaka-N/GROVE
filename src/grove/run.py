"""Independent entry point. No import, modification, or hot deployment of legacy code."""
import argparse
import fcntl
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from . import benchmarks
from .config import load,cpu_slots,validate
from .db import DB
from .clock import Clock
from .workspace import Workspace
from .sandbox import SandboxRunner
from .eval_server import EvalServer
from .io import atomic,read_json
from .recovery import recover
from .stages.common import Context
from .stages import explore,screen,collaborate


def run(config,root,*,resume=False,close_stale_pause=False,runner_factory=SandboxRunner,adapter_factory=None,slots=None):
    root=Path(root).resolve()
    if not resume and root.exists() and any(root.iterdir()): raise ValueError('New run requires an empty directory')
    root.mkdir(parents=True,exist_ok=True)
    with (root/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (root/'final_result.json').exists(): return read_json(root/'final_result.json')
        db=DB(root/'run.db'); gateway=None
        try:
            code_root=Path(__file__).parent
            provenance={str(p.relative_to(code_root)):hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(code_root.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
            if resume:
                frozen=db.get('config')
                if not frozen: raise ValueError('No frozen run configuration')
                if config is not None and config!=frozen: raise ValueError('Resume cannot change the experiment settings')
                if db.get('implementation')!=provenance: raise ValueError('Implementation changed; resume with the frozen source version')
                config=frozen
            else:
                validate(config); db.put('config',config); atomic(root/'config.json',config)
                db.put('stage','explore')
                db.put('implementation',provenance)
            clock=Clock(db,config['budget']['total_research_seconds'],config['budget']['pause_ack_timeout_seconds'])
            slots=slots or {'screen':cpu_slots(config,'screen'),'collab':cpu_slots(config,'collab')}
            runner=runner_factory(config,db,clock,root)
            runner.preflight()
            adapter=(adapter_factory(config,db,clock,runner,root) if adapter_factory else
                     benchmarks.create(config['benchmark'],config,db,clock,runner,root))
            task_text=adapter.prepare_task()
            task_hash=hashlib.sha256(task_text.encode()).hexdigest()
            if resume and db.get('task_description_sha256')!=task_hash:
                raise ValueError('Task description changed; do not resume with another protocol')
            db.put('task_description_sha256',task_hash)
            workspace=Workspace(root,db,adapter.direction)
            atomic(workspace.shared/'task.md',task_text)
            gateway=EvalServer(db,clock,workspace,adapter,runner,config,slots); gateway.start()
            ctx=Context(config,db,clock,workspace,runner,adapter,gateway,slots,task_text)
            if resume:
                recover(db,clock,workspace,gateway,close_stale_pause=close_stale_pause)
                for a in db.rows("SELECT * FROM attempts WHERE status='queued'"):
                    pool=slots['collab'] if a['stage']=='collaborate' else slots['screen']
                    gateway.enqueue(a['attempt_id'],pool[int(a['branch_id'][1:])%len(pool)])
                gateway.wait()
            db.put('final_cpus',slots['collab'][0])
            try:
                if clock.remaining()>0 and db.get('stage')=='explore': explore.run(ctx)
                if clock.remaining()>0 and db.get('stage')=='screen': screen.run(ctx)
                if clock.remaining()>0 and db.get('stage')=='collaborate': collaborate.run(ctx)
            except Exception as exc:
                error={'kind':type(exc).__name__,'message':str(exc),'wall_time':time.time()}
                db.put('last_error',error)
                db.put('error_history',db.get('error_history',[])+[error])
                # A stage cap is not the total research deadline. Preserve unfinished
                # exploration/screening for inspection/resume with their frozen caps.
                terminal = clock.remaining() <= 0 or (
                    db.get('stage') == 'collaborate' and
                    clock.remaining(db.get('collab_deadline',clock.total_deadline)) <= 0)
                if not isinstance(exc,TimeoutError) or not terminal: raise
            gateway.wait()
            if db.one("SELECT * FROM attempts WHERE status='uncertain'"):
                raise RuntimeError('Cannot finalize an unresolved official result')
            if db.get('pipeline_completed'): db.put('last_error',None)
            if db.get('research_ended') is None:
                db.put('research_ended',clock.now()); db.put('research_wall_ended',time.time())
            db.put('stage','finalize')
            result=adapter.finalize()
            result.update(research_seconds=db.get('research_ended')-db.get('started_wall'),
                degraded_exploration=db.get('explore_summary',{}).get('degraded'),
                wall_seconds=db.get('research_wall_ended')-db.get('started_wall'),accounting=db.accounting(),
                pipeline_error=db.get('last_error'),error_history=db.get('error_history',[]),
                pipeline_status='completed' if db.get('pipeline_completed') else 'incomplete')
            atomic(root/'final_result.json',result); db.put('stage','done')
            return result
        finally:
            if gateway: gateway.close()
            db.close()


def main():
    p=argparse.ArgumentParser(description='GROVE autonomous scientific research pipeline')
    p.add_argument('--config',type=Path)
    p.add_argument('--run-dir',type=Path)
    p.add_argument('--resume',type=Path)
    p.add_argument('--close-stale-pause',action='store_true')
    p.add_argument('--check-config',action='store_true',help='Validate configuration only; no processes or API requests')
    args=p.parse_args()
    config=load(args.config) if args.config else None
    if args.check_config:
        if config is None: p.error('--config is required')
        print(json.dumps(config,indent=2)); return
    if not args.resume and (config is None or args.run_dir is None): p.error('Use --config and --run-dir, or --resume')
    result=run(config,args.resume or args.run_dir,resume=bool(args.resume),close_stale_pause=args.close_stale_pause)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
