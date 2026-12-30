"""Task-native dimensions; resumable sequential sampling; agent-owned recombination."""
from threading import Event
from ..sandbox import AgentError
from .common import parallel
from ..io import atomic,read_json


def validate_dimensions(value,s):
    if not isinstance(value,list) or not s['min_dimensions']<=len(value)<=s['max_dimensions']:
        raise ValueError('Invalid number of exploration dimensions')
    ids=[]
    for d in value:
        if not isinstance(d,dict) or not all(isinstance(d.get(k),str) and d[k].strip() for k in ('id','name','scope')) or not isinstance(d.get('exclude'),str):
            raise ValueError('Dimension needs id, name, scope, exclude')
        if not d['id'].replace('_','').isalnum(): raise ValueError('Invalid dimension ID')
        ids.append(d['id'])
    if len(set(ids))!=len(ids): raise ValueError('Duplicate dimensions')
    return value


def run(ctx):
    db,s,b=ctx.db,ctx.c['strategy'],ctx.c['budget']
    now=ctx.clock.now()
    deadline=db.deadline('explore_deadline',now,b['explore_seconds'],ctx.clock.total_deadline)
    cutoff=db.deadline('rollout_deadline',now,b['explore_seconds'],deadline-b['recombine_reserve_seconds'])
    stop_at=cutoff-15  # Leave time for process cleanup and assembly before recombination.
    root=ctx.root/'exploration'; root.mkdir(exist_ok=True)
    if not db.get('audit_completed'):
        first=db.deadline('audit_deadline',now,b['audit_timeout_seconds'],stop_at)
        feedback=''
        for retry in range(2):
            end=db.deadline('audit_repair_deadline',ctx.clock.now(),120,min(first+120,stop_at)) if retry else first
            try:
                if ctx.clock.remaining(end)>0:
                    ctx.call('audit',root/'audit','audit',{'MIN_D':s['min_dimensions'],'MAX_D':s['max_dimensions'],
                        'FEEDBACK':feedback},end)
            except TimeoutError as exc:
                if exc.errno is not None: raise
            # Validate both files even when the audit hit its deadline.
            try:
                report=(root/'audit/audit.md').read_text()
                if not report.strip(): raise ValueError('Audit produced an empty report')
                dims=read_json(root/'audit/dimensions.json') if s['dimensions']=='auto' else s['dimensions']
                dims=validate_dimensions(dims,s)
                break
            except (ValueError,FileNotFoundError) as exc:
                if retry: raise
                feedback='Repair the existing artifacts only; do not repeat the audit. Validation error: '+str(exc)
        atomic(ctx.ws.shared/'audit.md',report)
        db.put('dimensions',dims); db.put('audit_completed',True)

    stop=Event()
    count=s['steps_per_rollout'] if s['rollout_mode']=='sequential' else 1
    def sample(d,index):
        role=f"rollout/{d['id']}/{index}"
        folder=root/f"dim_{d['id']}"/f'rollout_{index}'
        folder.mkdir(parents=True,exist_ok=True)
        states=db.get(role+'/steps',{})
        ordered=sorted(states,key=int)
        accepted=[folder/f'step-{j}.md' for j in ordered if states[j]=='accepted']
        if any(p.is_symlink() or not p.is_file() or not p.read_text().strip() for p in accepted):
            raise ValueError('Invalid accepted step on resume')
        for step in range(len(states)+1,count+1):
            if stop.is_set() or ctx.clock.remaining(stop_at)<=0: break
            if [states[k] for k in sorted(states,key=int)][-2:]==['failed','failed']: break
            output=folder/f'step-{step}.md'
            output.unlink(missing_ok=True)
            ok=False
            try:
                ctx.call(role,folder,'rollout',{'DIMENSION':d['name'],'SCOPE':d['scope'],'EXCLUDE':d['exclude'],
                    'STEP':step,'M':s['steps_per_rollout'],'MODE':s['rollout_mode'],'OUTPUT':output.name,
                    'EARLIER':', '.join(p.name for p in accepted) or 'No earlier accepted files.'},
                    min(stop_at,ctx.clock.now()+b['proposal_timeout_seconds']),stop_event=stop,
                    mounts=[(p,'/workspace/'+p.name,'ro') for p in accepted])
                ok=not output.is_symlink() and output.is_file() and bool(output.read_text().strip())
            except TimeoutError as exc:
                if exc.errno is not None: raise
            except UnicodeDecodeError: pass
            except AgentError as exc:
                if exc.kind=='cancelled' and stop.is_set(): return
                if exc.kind!='transient_api': raise
            if ok: accepted.append(output)
            elif output.is_symlink() or output.exists(): output.replace(folder/f'step-{step}.failed.md')
            states[str(step)]='accepted' if ok else 'failed'
            db.put(role+'/steps',states)
        if accepted: atomic(folder/'rollout.md','\n\n'.join(p.read_text() for p in accepted))
        return d['id'],folder/'rollout.md',len(accepted),len(states)

    def rollout(item):
        try: return sample(*item)
        except Exception:
            stop.set()
            raise

    dims=db.get('dimensions')
    results=parallel([(d,r) for d in dims for r in range(1,s['rollouts_per_dimension']+1)],
                     ctx.c['resources']['explore_workers'],rollout)
    mounts=[]; inputs=[]; summary={d['id']:dict(accepted=0,failed=0,unstarted=0) for d in dims}
    for dim,path,n,started in results:
        row=summary[dim]
        row['accepted']+=n; row['failed']+=started-n; row['unstarted']+=count-started
        if n:
            target='/exploration/'+path.relative_to(root).as_posix()
            mounts.append((path,target,'ro'))
            inputs.append(f'{dim}: {target}')
    missing=[d for d,row in summary.items() if not row['accepted']]
    inputs.extend(f'{d}: no accepted proposals' for d in missing)
    db.put('explore_summary',dict(dimensions=summary,degraded=bool(missing)))
    if not mounts: raise ValueError('no_valid_proposals')
    if not db.get('recombination'):
        folder=root/'recombine'; (folder/'proposals').mkdir(parents=True,exist_ok=True)
        for retry in range(2):
            ctx.call('recombine',folder,'recombine',{'INPUTS':'\n'.join(inputs),'K':s['groups'],'N':s['methods_per_group'],
                'CPUS':ctx.c['resources']['screen_cpus_per_worker'],'STEP_MINUTES':b['step_timeout_seconds']/60,
                'FEEDBACK':db.get('recombine_error','')},deadline,mounts=mounts)
            try:
                groups=read_json(folder/'groups.json')
                expected={f'group-{i}' for i in range(1,s['groups']+1)}
                if not isinstance(groups,dict) or set(groups)!=expected or any(not isinstance(v,list) or len(v)!=s['methods_per_group'] for v in groups.values()): raise ValueError('Group sizes mismatch')
                ids=[bid for group in groups.values() for bid in group]
                if not all(isinstance(i,str) for i in ids) or len(ids)!=len(set(ids)): raise ValueError('Invalid or duplicate branch ID')
                expected_ids={f'b{i:03d}' for i in range(1,s['groups']*s['methods_per_group']+1)}
                if set(ids)!=expected_ids: raise ValueError('Branch ID set mismatch')
                for bid in ids:
                    if not (folder/'proposals'/f'{bid}.md').read_text().strip(): raise ValueError('Empty method')
                break
            except (ValueError,FileNotFoundError) as exc:
                db.put('recombine_error',str(exc))
                if retry: raise
        db.put('recombination',groups)
        reserve=folder/'reserve_pool.md'
        atomic(ctx.ws.shared/'reserve_pool.md',reserve.read_text() if reserve.exists() else 'No reserve candidates recorded.\n')
    for group,ids in db.get('recombination').items():
        for bid in ids:
            ctx.ws.add(bid,group,'initial',(root/'recombine/proposals'/f'{bid}.md').read_text())
    db.put('stage','screen'); ctx.ws.refresh()
