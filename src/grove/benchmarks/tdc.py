"""Five independent seeds; validation chooses, hidden test is terminal only."""
from pathlib import Path
from .base import BenchmarkAdapter
from ..io import read_json,atomic


class TDCAdapter(BenchmarkAdapter):
    entrypoint='solution.py'
    def prepare_task(self):
        text=super().prepare_task()
        self.task=read_json(self.opts['task_metadata'])
        self.metric=self.task['metric']['name']; self.direction=self.task['metric']['direction']
        if (self.public/'private').exists(): raise ValueError('Public directory contains private data')
        self.host_worker(Path(__file__).with_name('tdc_worker.py'),
            {'task':self.task,'public':str(self.public),'mode':'inspect'},self.root/'preflight',timeout=60)
        return text

    def mounts(self):
        # Explicit file whitelist: no sibling labels, metadata or private directory.
        names=['test.parquet']+[f'splits/seed_{i}/{part}.parquet' for i in range(1,6) for part in ('train','valid')]
        data=[(self.public/name,'/data/'+name,'ro') for name in names]
        return data+[mount for mount in super().mounts() if mount[1]!='/data']

    def prompt_protocol(self,stage):
        if stage not in ('execute','collaborate'):
            return 'Task protocol reference: later execution uses solution.py with five separate train/valid splits and Sample_ID/Y prediction files. Compare validation only; test labels are private. No cross-seed label pooling. This phase only inspects, proposes or selects; do not implement, train, generate predictions or submit.'
        return '''TDC protocol: solution.py --task-data /data --output-dir PATH --mode validation|test --seeds 1,2,3,4,5.
Only successful independently executed collaboration submissions compete for hidden test by mean validation score across the five seeds. Screening scores alone cannot qualify.
Use one global method specification, independently fitted on each seed's training split. No cross-seed labeled pooling or preprocessing fitting. Validate on that seed's valid split. Test labels are private and never available for research. General pretrained representations are allowed; target-label lookup is prohibited.
In BOTH validation and test modes, solution.py must write seed_1.parquet .. seed_5.parquet DIRECTLY into the directory passed to --output-dir. Never append validation_predictions/ or predictions/ inside that argument. Use unique Sample_ID and finite Y aligned to the requested split, and probabilities in [0,1] for classification.
Screening example: run solution.py with --output-dir /workspace/output/validation_predictions --mode validation; then run grove-submit --output-dir /workspace/output. The executable output directory and submission root are DIFFERENT levels. Optional screening test files go in /workspace/output/predictions/.
During host execution the script receives --output-dir /out and must write /out/seed_1.parquet etc., in either mode. Frozen source must run without unrecorded local weights. Final test may refit train+valid using the locked global method; it cannot choose another method.'''

    def execute(self,source,output,cpus,deadline,logs,mode='validation'):
        output=Path(output)
        target=output/('validation_predictions' if mode=='validation' else 'predictions')
        target.mkdir(parents=True,exist_ok=True)
        working=self.execution_source(source,logs)
        self.runner.program(working,[self.config['env']['python'],'solution.py','--task-data','/data',
            '--output-dir','/out','--mode',mode,'--seeds','1,2,3,4,5'],cpus=cpus,
            mounts=[*self.mounts(),(target,'/out','rw')],env={'DATA_DIR':'/data','OUTPUT_DIR':'/out'},deadline=deadline,logs=logs)

    def evaluate(self,attempt,output,lock):
        missing=[f'validation_predictions/seed_{i}.parquet' for i in range(1,6)
                 if not (Path(output)/'validation_predictions'/f'seed_{i}.parquet').is_file()]
        if missing:
            raise ValueError('Missing prediction files: '+', '.join(missing)+
                '. grove-submit --output-dir must point to the PARENT of validation_predictions, '
                'for example /workspace/output, not /workspace/output/validation_predictions.')
        return self.host_worker(Path(__file__).with_name('tdc_worker.py'),
            {'task':self.task,'public':str(self.public),'output':str(output),'mode':'validation'},
            Path(attempt['evidence_dir'])/'scoring',timeout=self.config['budget']['eval_timeout_seconds'])

    def best_collaboration(self):
        # Screen submissions supply predictions. Only collaboration reproduces
        # validation from the frozen source that will be refit for hidden test.
        order={'maximize':'DESC','minimize':'ASC'}[self.direction]
        return self.db.one(f"""SELECT * FROM attempts
            WHERE stage='collaborate' AND independently_executed=1
              AND status='succeeded' AND score IS NOT NULL
            ORDER BY score {order}, created_at, rowid LIMIT 1""")

    def finalize(self):
        best=self.best_collaboration()
        final=self.root/'final-test'
        for marker in ('execution-started.json','execution-complete.json'):
            if (final/marker).exists():
                if not best or read_json(final/marker)['selected_attempt']!=best['attempt_id']:
                    raise RuntimeError('Locked test attempt differs from collaboration winner; reconcile before scoring')
        if not best: return {'status':'no_valid_result','reason':'no_valid_collaboration'}
        root=Path(best['evidence_dir'])
        # Locked refit is terminal execution, not a new research opportunity.
        if not (final/'execution-complete.json').exists():
            if (final/'execution-started.json').exists():
                raise RuntimeError('Interrupted terminal refit requires reconciliation; do not silently retrain outside budget')
            atomic(final/'execution-started.json',{'selected_attempt':best['attempt_id']})
            deadline=self.clock.now()+self.config['budget']['eval_timeout_seconds']
            # Runner's research clock normally forbids post-budget training. A separate
            # explicit terminal process below has wall cap and no agent/API access.
            target=final/'output/predictions'; target.mkdir(parents=True)
            cpus=self.db.get('final_cpus')
            working=self.execution_source(root/'source',final/'execution')
            args,env=self.runner.container(working,cpus,[*self.mounts(),(target,'/out','rw')],
                {'DATA_DIR':'/data','OUTPUT_DIR':'/out'},[self.config['env']['python'],'solution.py',
                '--task-data','/data','--output-dir','/out','--mode','test','--seeds','1,2,3,4,5'])
            code=self.runner.process(args,cwd=working,env=env,deadline=deadline,role='official',
                log_dir=final/'execution',wall_timeout=self.config['budget']['eval_timeout_seconds'])
            if code: raise RuntimeError('Locked test refit failed; cannot select another method using test')
            atomic(final/'execution-complete.json',{'selected_attempt':best['attempt_id']})
        result=self.host_worker(Path(__file__).with_name('tdc_worker.py'),
            {'task':self.task,'public':str(self.public),'output':str(final/'output'),'mode':'test',
             'benchmark_data_root':self.opts['benchmark_data_root']},final/'scoring',
            timeout=self.config['budget']['eval_timeout_seconds'])
        return {'status':'completed','selected_attempt_id':best['attempt_id'],'selected_stage':best['stage'],
                'validation':best['score'],'test':result}
