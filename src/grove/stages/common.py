import concurrent.futures
import json
import os
from pathlib import Path
from ..io import atomic


def job_memory_gib(config):
    configured=(config.get('resources') or {}).get('memory_gib')
    if isinstance(configured,(int,float)) and configured>0: return int(configured)
    for path in (Path('/sys/fs/cgroup/memory.max'),Path('/sys/fs/cgroup/memory/memory.limit_in_bytes')):
        try:
            raw=path.read_text().strip()
            if raw.isdigit() and 0<int(raw)<(1<<50): return max(1,int(int(raw)/(1024**3)))
        except OSError: pass
    slurm=os.environ.get('SLURM_MEM_PER_NODE','').strip()
    if slurm.isdigit() and int(slurm)>0: return max(1,int(int(slurm)/1024))
    return None


def parallel(items,workers,function):
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(function,item) for item in items]
        results=[]; errors=[]
        for future in futures:
            try: results.append(future.result())
            except Exception as exc: errors.append(exc)
        if errors: raise errors[0]
        return results


class Context:
    def __init__(self,config,db,clock,workspace,runner,adapter,gateway,slots,task_text):
        self.c,self.db,self.clock,self.ws,self.runner,self.adapter,self.gateway=config,db,clock,workspace,runner,adapter,gateway
        self.slots,self.task_text=slots,task_text
        self.root=workspace.root

    def call(self,role,workspace,template,values,deadline,*,cpus=None,mounts=(),branch=None,env=None,on_start=None,completion=None,continuation=None,stop_event=None):
        workspace=Path(workspace); workspace.mkdir(parents=True,exist_ok=True)
        if continuation is not None:
            prompt=continuation
        else:
            text=(Path(__file__).parents[1]/'prompts'/(template+'.md')).read_text()
            for key,value in values.items(): text=text.replace('{{'+key+'}}',str(value))
            text=text.replace('{{BENCHMARK_PROTOCOL}}',self.adapter.prompt_protocol(template))
            reference='TASK REFERENCE — scientific requirements for eventual implementations, not your current assignment.\n<task_reference>\n'+self.task_text+'\n</task_reference>\n\n'
            seconds=int(self.clock.remaining(deadline))
            timing=(f'Remaining execution budget for this turn: {seconds} seconds. Save required outputs before the deadline.'
                    if template in ('execute','collaborate') else
                    f'Call deadline to finish THIS {template} turn and write its decision/artifact: {seconds} seconds. '
                    '(This is ONLY the timeout for writing this response, NOT the remaining screening/research stage budget.)')
            prompt=reference+'CURRENT ASSIGNMENT ('+template+'):\n'+text+'\n'+timing+'\n'
            if self.c.get('budget') and self.c.get('resources'):
                b,r=self.c['budget'],self.c['resources']
                prompt+=('Execution resources for proposed methods (distinct from this call deadline): '
                    f"each screening step has at most {b['step_timeout_seconds']} research seconds TOTAL for coding, training, writing outputs and submission; "
                    f"{r['screen_cpus_per_worker']} CPUs per execution worker, up to {r['screen_workers']} concurrent workers. "
                    f"GPU enabled: {r['enable_gpu']}; the allocated GPU resources are shared, not dedicated per worker. "
                    f"Later collaboration has at most {b['collab_seconds']} seconds and {r['collab_cpus_per_worker']} CPUs per worker. "
                    'Queueing and remaining stage time can shorten a step. Do not assume a longer execution allowance from the task reference.\n')
                mem=job_memory_gib(self.c)
                if mem:
                    s_ram=max(1,int(mem*0.85/r['screen_workers']))
                    c_ram=max(1,int(mem*0.85/r['collab_workers']))
                    ram_note=f'Job total RAM is ~{mem} GiB shared across concurrent workers (~{s_ram} GiB safe per screening worker, ~{c_ram} GiB safe per collaboration worker). '
                else:
                    ram_note='Job RAM is shared across concurrent workers. '
                prompt+=(ram_note+'Avoid spawning many memory-duplicating Python worker processes (e.g. joblib/multiprocessing n_jobs equal to all CPUs on large arrays); '
                    'prefer multi-threaded NumPy/OpenMP/PyTorch or small process pools (<=2-4 workers) with chunked or memory-mapped data.\n')
            if template not in ('execute','collaborate'):
                prompt+='This is a '+template+' turn only. Do not implement, train, generate predictions, or submit. Perform only the inspection/proposal/decision work above, write its requested artifacts, then finish. The run.py/solution.py instructions in the task reference apply to later execution agents.\n'
        if template=='collaborate': shared_mounts=[(self.ws.shared,'/shared','ro')]
        elif template=='replenish': shared_mounts=[(self.ws.shared/n,'/shared/'+n,'ro') for n in ('audit.md','global_history.md','reserve_pool.md')]
        elif template in ('rollout','recombine','execute','select'): shared_mounts=[(self.ws.shared/'audit.md','/shared/audit.md','ro')]
        else: shared_mounts=[]
        planning=template in ('rollout','recombine')
        mounts=[*shared_mounts,*mounts] if planning else [*self.adapter.mounts(),*shared_mounts,*mounts]
        if template in ('execute','collaborate'):
            mounts.append((workspace/'METHOD.md','/workspace/METHOD.md','ro'))
        self.runner.run(role,workspace,prompt,cpus=cpus or self.slots['screen'][0],deadline=deadline,
            mounts=mounts,env={} if planning else {**self.adapter.environment(),**(env or {})},
            branch=branch,on_start=on_start,completion=completion,stop_event=stop_event)

    def next_ids(self,count):
        rows=self.db.rows('SELECT branch_id FROM branches')
        start=max([int(r['branch_id'][1:]) for r in rows] or [0])+1
        return [f'b{i:03d}' for i in range(start,start+count)]

    def manifest(self,name,value):
        self.db.put(name,value)
        self.ws.refresh()
