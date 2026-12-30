"""Pinned official evaluator and validity judge; unconfirmed requests block scoring."""
import json
import shutil
import time
import uuid
from pathlib import Path
from .base import BenchmarkAdapter
from ..io import atomic,read_json
from .review_evidence import build_trace


class NatureBenchAdapter(BenchmarkAdapter):
    entrypoint='run.py'
    def prepare_task(self):
        self.package=Path(self.opts['task_package']).resolve()
        if self.public != self.package/'problem': raise ValueError('NatureBench public_dir must be the exact problem directory')
        self.metric='aggregate_improvement'; self.direction='maximize'
        if not (Path(self.opts['source'])/'eval_service.py').is_file(): raise FileNotFoundError('Official eval_service.py')
        return super().prepare_task()

    def prompt_protocol(self,stage):
        validity = (' Scientific validity applies in every phase: public availability is not permission to recover targets. '
            'Do not extract answers from auxiliary tables, annotation catalogs, IDs, cross-instance files or answer-book membership lookups. '
            'Use genuine generalizable modeling, learning, fitting or optimization permitted by the task. '
            'Legitimate auxiliary features are allowed only when they do not reveal evaluation targets. '
            'A high official score does not imply scientific validity: final submissions must pass the official validity judge. '
            'Record discovered answer-recovery paths as prohibited; never propose or promote them.')
        if stage not in ('execute','collaborate'):
            return 'Task protocol reference: later execution uses run.py, DATA_DIR=/data/data, and native outputs under OUTPUT_DIR. Every task instance is required; official missing-instance penalties apply. Private reference/evaluation files are unavailable. In this phase, inspect or reason about these requirements only; do not implement or train.' + validity
        return '''NatureBench protocol: implement run.py. DATA_DIR=/data/data and OUTPUT_DIR are provided; write native task outputs to OUTPUT_DIR. Solve every required instance and follow the original task's training/data constraints. Official feedback is allowed during research; private evaluation/reference files are not available. Missing instances retain official penalties. No five-seed/Parquet contract is imposed. Frozen code must reproduce outputs from public data and the fixed environment without unrecorded local weights. For screening, use an output directory inside /workspace and pass it to grove-submit --output-dir. Collaboration submissions execute run.py in a fresh directory.''' + validity

    def execute(self,source,output,cpus,deadline,logs):
        Path(output).mkdir(parents=True,exist_ok=True)
        working=self.execution_source(source,logs)
        self.runner.program(working,[self.config['env']['python'],'run.py'],cpus=cpus,
            mounts=[*self.mounts(),(output,'/out','rw')],env={'DATA_DIR':'/data/data','OUTPUT_DIR':'/out'},deadline=deadline,logs=logs)

    def environment(self):
        return {'DATA_DIR':'/data/data','OUTPUT_DIR':'/workspace/output'}

    def evaluate(self,attempt,output,lock):
        with lock:
            if self.db.one("SELECT * FROM attempts WHERE status='uncertain'"):
                raise RuntimeError('Unresolved official submission blocks further scoring')
            if self.clock.remaining(attempt['deadline'])<=0: raise TimeoutError('No remaining scoring admission time')
            request={'action':'score','source':self.opts['source'],'task':self.config['task'],
                     'package':str(self.package),'output':str(output),'journal':str(self.root/'official'),
                     'request_id':attempt['attempt_id']}
            with self.clock.pause():
                self.db.execute("UPDATE attempts SET phase='official_requesting' WHERE attempt_id=?",(attempt['attempt_id'],))
                return self.host_worker(Path(__file__).with_name('naturebench_worker.py'),request,
                    Path(attempt['evidence_dir'])/'official',timeout=self.config['budget']['eval_timeout_seconds'])

    def finalize(self):
        best=self.db.best(direction=self.direction)
        if not best: return {'status':'no_valid_result'}
        evidence=Path(best['evidence_dir']); view=self.root/'judge'
        verdict=view/'result.json'
        if verdict.exists():
            if read_json(view/'selection.json')['attempt_id']!=best['attempt_id']: raise RuntimeError('Selected judge attempt changed')
            result=read_json(verdict)
        else:
            if (view/'started.json').exists(): raise RuntimeError('Interrupted judge requires explicit reconciliation; no automatic reroll')
            view.mkdir(exist_ok=True)
            if not (view/'workspace').exists(): shutil.copytree(evidence/'source',view/'workspace')
            if not (view/'workspace/output').exists(): shutil.copytree(evidence/'output',view/'workspace/output')
            atomic(view/'selection.json',{'attempt_id':best['attempt_id'],'official_id':best['official_id']})
            atomic(view/'trace.json',build_trace(self.root,self.db,best))
            atomic(view/'started.json',{'started_at':time.time()})
            rid=uuid.uuid4().hex
            self.db.execute('INSERT INTO agent_runs(run_id,stage,status,log_dir,started_at) VALUES(?,?,?,?,?)',
                            (rid,'judge','running',str(view),time.time()))
            try:
                result=self.host_worker(Path(__file__).with_name('naturebench_worker.py'),
                    {'action':'judge','source':self.opts['source'],'task':self.config['task'],
                     'package':str(self.package),'view':str(view),'best':best,'model':self.config['model'],
                     'journal':str(self.root/'official')},view,timeout=self.config['budget']['judge_timeout_seconds'])
            finally:
                usage=read_json(view/'usage.json') if (view/'usage.json').exists() else {}
                self.db.execute('UPDATE agent_runs SET status=?,tokens_in=?,tokens_out=?,finished_at=? WHERE run_id=?',
                    ('completed' if verdict.exists() else 'interrupted',usage.get('input_tokens',0),usage.get('output_tokens',0),time.time(),rid))
        return {'status':'completed' if result.get('is_valid') is True else 'review_required',
                'selected_attempt_id':best['attempt_id'],'score':best['score'],'judge':result,
                'independently_executed':bool(best['independently_executed'])}
