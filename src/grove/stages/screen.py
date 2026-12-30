"""Global round barriers; selector intent, dispatch, and actual execution are distinct."""
import json
import math
import queue
import time
from collections import deque
from .common import parallel
from ..io import atomic,read_json


def validate_decision(decision,members,quota,valid,max_runs,shortfall=False):
    if not isinstance(decision,dict) or set(decision)!={'keep','run'}: raise ValueError('Decision requires keep and run')
    keep,runs=decision['keep'],decision['run']
    if any(not isinstance(x,list) or any(not isinstance(v,str) for v in x) or len(set(x))!=len(x) for x in (keep,runs)):
        raise ValueError('Decision lists must contain unique IDs')
    if not set(runs)<=set(keep)<=set(members): raise ValueError('run must be a subset of keep and candidates')
    if len(runs)>max_runs: raise ValueError('Too many requested runs')
    if runs:
        if len(keep)<quota: raise ValueError('Cannot discard required finalists before repair')
        if not shortfall and len(set(keep)&set(valid))<quota and set(runs)<=set(valid):
            raise ValueError('Insufficient valid finalists: request recovery of an unscored retained branch, not only polishing scored branches')
        if len(keep)==quota and set(keep)<=set(valid): raise ValueError('Advancement already decided; do not polish locked winners')
    else:
        target=min(quota,len(valid)) if shortfall else quota
        if len(keep)!=target or not set(keep)<=set(valid):
            raise ValueError(f'Final keep must contain exactly {target} IDs from host-accepted candidates {valid}; local reports are not accepted scores. '+
                             ('Write {"keep":[],"run":[]} when closing this empty auxiliary group.' if shortfall and target==0 else 'Do not fill failed slots.'))
    return decision


def dispatch(requests,slots,remaining,step_seconds,min_seconds,selection_seconds,round_num):
    queues={scope:deque(r for r in requests if r['scope']==scope) for scope in dict.fromkeys(r['scope'] for r in requests)}
    keys=list(queues)
    if keys: keys=keys[(round_num-1)%len(keys):]+keys[:(round_num-1)%len(keys)]
    ordered=[]
    while any(queues.values()):
        for scope in keys:
            if queues[scope]: ordered.append(queues[scope].popleft())
    usable=remaining-selection_seconds
    waves=0 if usable<min_seconds else 1+max(0,math.floor((usable-min_seconds)/step_seconds))
    cap=waves*slots
    return ordered[:cap],ordered[cap:]


def execute_batch(ctx,items,deadline):
    slots=queue.Queue()
    for slot in ctx.slots['screen']: slots.put(slot)
    def execute(item):
        step=ctx.db.one('SELECT * FROM steps WHERE step_id=?',(item['step_id'],))
        if step['status']!='planned': return
        cpus=slots.get(); bid=step['branch_id']; env=None
        state,error='failed',None
        try:
            stop=min(deadline-ctx.c['budget']['select_timeout_seconds'],ctx.clock.now()+ctx.c['budget']['step_timeout_seconds'])
            if ctx.clock.remaining(stop)<ctx.c['budget']['min_effective_step_seconds']:
                state='skipped'; error='Insufficient execution and closing time'; return
            env=ctx.gateway.issue(bid,step['step_id'],'screen',stop,cpus)
            def started():
                ctx.db.execute("UPDATE steps SET status='running',started_at=COALESCE(started_at,?) WHERE step_id=?",(time.time(),step['step_id']))
                ctx.db.execute("UPDATE branches SET status='active',started_at=COALESCE(started_at,?) WHERE branch_id=?",(time.time(),bid))
            ctx.call('screen/'+bid,ctx.ws.branch(bid),'execute',{'BRANCH':bid,'STEP':step['step_num'],'CPUS':len(cpus),
                'MAX_SUCCESS':ctx.c['budget']['max_screen_success_per_step']},stop,
                cpus=cpus,branch=bid,env=env,on_start=started,
                mounts=[(ctx.root/'views'/bid,'/workspace/.grove','ro')],
                completion=lambda:bool(ctx.db.one("SELECT attempt_id FROM attempts WHERE step_id=? AND status='succeeded'",(step['step_id'],))))
            ctx.gateway.wait(bid)
            state='completed' if ctx.db.one("SELECT attempt_id FROM attempts WHERE step_id=? AND status='succeeded'",(step['step_id'],)) else 'failed'
            if state=='failed': error='No accepted new submission'
        except TimeoutError: state='timed_out'; error='Step deadline reached'
        except Exception as exc: error=str(exc)
        finally:
            if env: ctx.gateway.revoke(env['GROVE_EVAL_TOKEN'])
            ctx.gateway.wait(bid)
            ctx.db.execute('UPDATE steps SET status=?,error_summary=?,finished_at=? WHERE step_id=?',(state,error,time.time(),step['step_id']))
            ctx.db.execute("UPDATE branches SET status='skipped' WHERE branch_id=? AND started_at IS NULL",(bid,))
            ctx.ws.refresh(); slots.put(cpus)
    parallel(items,len(ctx.slots['screen']),execute)


def select(ctx,stage,scope,state,round_num,deadline):
    existing=ctx.db.one('SELECT * FROM decisions WHERE stage=? AND scope=? AND round_num=?',(stage,scope,round_num))
    if existing: return {'keep':json.loads(existing['keep_json']),'run':json.loads(existing['requested_json'])}
    members=state['members']; quota=state['quota']; b=ctx.c['budget']
    valid=[bid for bid in members if ctx.db.best(bid,ctx.adapter.direction)]
    unscored=[bid for bid in members if bid not in valid]
    max_runs=len(members) if ctx.clock.remaining(deadline)>=b['select_timeout_seconds']+b['min_effective_step_seconds'] else 0
    folder=ctx.root/'selections'/stage/scope/str(round_num); folder.mkdir(parents=True,exist_ok=True)
    previous=ctx.db.one('SELECT * FROM decisions WHERE stage=? AND scope=? ORDER BY round_num DESC LIMIT 1',(stage,scope))
    atomic(folder/'previous_selection.md',json.dumps(previous,ensure_ascii=False,indent=2))
    mounts=[]
    for bid in members:
        mounts.extend([(ctx.ws.branch(bid),f'/workspace/candidates/{bid}','ro'),
                       (ctx.root/'views'/bid,f'/workspace/candidates/{bid}/.grove','ro')])
    error=''
    call_deadline=min(deadline,ctx.clock.now()+b['select_timeout_seconds'])
    for retry in range(2):
        ctx.call('select/'+stage+'/'+scope,folder,'select',{'SCOPE':scope,'QUOTA':quota,
            'MAX_RUNS':max_runs,'CANDIDATES':', '.join(members),'SHORTFALL':scope=='group-aux',
            'STAGE_REMAINING':int(ctx.clock.remaining(deadline)),
            'VALID_CANDIDATES':', '.join(valid) or 'NONE',
            'UNSCORED_CANDIDATES':', '.join(unscored) or 'NONE',
            'FINAL_COUNT':min(quota,len(valid)) if scope=='group-aux' else quota,
            'FEEDBACK':error},call_deadline,mounts=mounts)
        try:
            decision=validate_decision(read_json(folder/'decision.json'),members,quota,valid,max_runs,scope=='group-aux')
            for bid in decision['run']:
                review=folder/'reviews'/f'{bid}.md'
                if not review.exists() or not review.read_text().strip(): raise ValueError('Missing review for requested rerun')
                atomic(ctx.ws.branch(bid)/'REVIEW.md',review.read_text())
            break
        except (ValueError,OSError) as exc:
            error=str(exc)
            if retry: raise RuntimeError('Selector cannot produce valid advancement: '+error) from exc
    ctx.db.execute('INSERT INTO decisions(stage,scope,round_num,keep_json,requested_json,scheduled_json,deferred_json,finished,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (stage,scope,round_num,json.dumps(decision['keep']),json.dumps(decision['run']),'[]','[]',int(not decision['run']),time.time()))
    return decision


def replenish(ctx,stage,state,deadline):
    s=ctx.c['strategy']; origin='aux_intra' if stage=='intra' else 'aux_inter'
    key=f"replenishment/{stage}/{state['round']}"
    saved=ctx.db.get(key)
    maximum=s['replenish_intra_max'] if stage=='intra' else s['replenish_inter_max']
    count=ctx.db.one("SELECT COUNT(*) n FROM branches WHERE origin=? AND status!='skipped'",(origin,))['n']
    if saved is None and (not s['replenish_enabled'] or count>=maximum): return []
    # No supplemental-only round and no additions ahead of deferred principal work.
    if saved is None and (state['deferred'] or not any(r['scope']!='group-aux' for r in state['scheduled'])): return []
    b=ctx.c['budget']
    if saved is None and ctx.clock.remaining(deadline)<b['proposal_timeout_seconds']+b['select_timeout_seconds']+b['min_effective_step_seconds']: return []
    if saved is None:
        saved={'ids':ctx.next_ids(maximum-count)}
        ctx.db.put(key,saved)
    ids=saved['ids']
    folder=ctx.root/'replenishment'/stage/str(state['round']); folder.mkdir(parents=True,exist_ok=True)
    if 'added' not in saved:
        ctx.call('replenish/'+stage,folder,'replenish',{'IDS':', '.join(ids),'MAX_NEW':len(ids),
                 'STAGE_REMAINING':int(ctx.clock.remaining(deadline))},
                 min(deadline-b['min_effective_step_seconds']-b['select_timeout_seconds'],ctx.clock.now()+b['proposal_timeout_seconds']))
        result=read_json(folder/'replenish.json')
        saved['added']=result.get('added')
    added=saved['added']
    if not isinstance(added,list) or len(set(added))!=len(added) or not set(added)<=set(ids): raise ValueError('Invalid supplemental IDs')
    ctx.db.put(key,saved)
    requests=[]
    scope='group-aux' if stage=='intra' else 'inter'
    for bid in added:
        method=(folder/'proposals'/f'{bid}.md').read_text()
        if not method.strip(): raise ValueError('Empty supplemental method')
        ctx.ws.add(bid,scope,origin,method)
        group=state['scopes'].setdefault(scope,{'members':[],'quota':s['replenish_intra_keep'],'finished':False})
        if bid not in group['members']: group['members'].append(bid)
        group['finished']=False
        requests.append({'scope':scope,'branch':bid})
    return requests


def scope_loop(ctx,stage,initial,deadline):
    key='screen/'+stage
    state=ctx.db.get(key)
    if state is None:
        state={'round':1,'phase':'execute' if stage=='intra' else 'select','scopes':initial,'scheduled':[], 'deferred':[]}
        if stage=='intra':
            state['scheduled']=[{'scope':g,'branch':bid,'step_id':ctx.db.new_step(bid,'screen','intra/initial/'+bid)} for g,x in initial.items() for bid in x['members']]
        ctx.db.put(key,state)
    while state['phase']!='done':
        if state['phase']=='execute':
            execute_batch(ctx,state['scheduled'],deadline)
            state['phase']='select'; ctx.db.put(key,state)
        if state['phase']=='select':
            scopes=[g for g,x in state['scopes'].items() if not x['finished']]
            results=parallel(scopes,ctx.c['resources']['explore_workers'],
                lambda g:(g,select(ctx,stage,g,state['scopes'][g],state['round'],deadline)))
            requests=[]
            for group,decision in results:
                old=state['scopes'][group]
                for bid in set(old['members'])-set(decision['keep']):
                    ctx.db.execute("UPDATE branches SET status='eliminated' WHERE branch_id=?",(bid,))
                old.update(members=decision['keep'],finished=not decision['run'])
                requests.extend({'scope':group,'branch':bid} for bid in decision['run'])
            if all(g['finished'] for g in state['scopes'].values()):
                state['phase']='done'; ctx.db.put(key,state); break
            b=ctx.c['budget']
            state['scheduled'],state['deferred']=dispatch(requests,len(ctx.slots['screen']),ctx.clock.remaining(deadline),
                b['step_timeout_seconds'],b['min_effective_step_seconds'],b['select_timeout_seconds'],state['round'])
            for group in scopes:
                ctx.db.execute('UPDATE decisions SET scheduled_json=?,deferred_json=? WHERE stage=? AND scope=? AND round_num=?',
                    (json.dumps([r['branch'] for r in state['scheduled'] if r['scope']==group]),json.dumps([r['branch'] for r in state['deferred'] if r['scope']==group]),stage,group,state['round']))
            state['phase']='replenish'; ctx.db.put(key,state)
        if state['phase']=='replenish':
            # Persist additions before execution; pending reservations count against admission.
            state['scheduled']+=replenish(ctx,stage,state,deadline)
            for request in state['scheduled']:
                request['step_id']=ctx.db.new_step(request['branch'],'screen',f"{stage}/{state['round']+1}/{request['branch']}")
            state['round']+=1; state['phase']='execute'; ctx.db.put(key,state)
    return [bid for group in state['scopes'].values() for bid in group['members']]


def run(ctx):
    c,s=ctx.c,ctx.c['strategy']
    deadline=ctx.db.deadline('screen_deadline',ctx.clock.now(),c['budget']['screen_max_seconds'],
                             ctx.clock.total_deadline-c['budget']['collab_seconds'])
    initial={g:{'members':ids,'quota':s['group_keep'],'finished':False} for g,ids in ctx.db.get('recombination').items()}
    intra=scope_loop(ctx,'intra',initial,deadline)
    winners=scope_loop(ctx,'inter',{'inter':{'members':intra,'quota':s['final_keep'],'finished':False}},deadline)
    if len(winners)!=s['final_keep']: raise RuntimeError('Insufficient finalists')
    with ctx.db.transaction() as conn:
        for bid in winners:
            best=ctx.db.best(bid,ctx.adapter.direction)
            if not best: raise RuntimeError('Finalist lacks an accepted submission')
            conn.execute("UPDATE branches SET status='finalist',selected_attempt_id=? WHERE branch_id=?",(best['attempt_id'],bid))
    ctx.db.put('stage','collaborate'); ctx.ws.refresh()
