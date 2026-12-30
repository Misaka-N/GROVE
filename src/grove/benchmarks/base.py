"""Native task protocols share execution machinery, not scientific scoring rules."""
import os
import shutil
import ast
from pathlib import Path
from ..io import atomic,read_json


class BenchmarkAdapter:
    entrypoint=None
    def __init__(self,config,db,clock,runner,root):
        self.config,self.db,self.clock,self.runner,self.root=config,db,clock,runner,Path(root)
        self.opts=config['env']['benchmark_opts']
        self.public=Path(self.opts['public_dir']).expanduser().resolve()
        self.venv=self.opts.get('task_venv')
        self.metric='score'; self.direction='maximize'

    def prepare_task(self):
        if not self.public.is_dir(): raise FileNotFoundError(self.public)
        for file in self.public.rglob('*'):
            if file.is_symlink(): raise ValueError('Public task data contains a symlink')
        instruction=self.public/self.opts.get('instructions','README.md')
        return instruction.read_text()

    def mounts(self):
        mounts=[(self.public,'/data','ro')]
        if self.venv: mounts.append((Path(self.venv).expanduser(),'/env/venv','ro'))
        for source in self.opts.get('runtime_mounts',[]): mounts.append((source,source,'ro'))
        return mounts

    def environment(self):
        return {'DATA_DIR':'/data','OUTPUT_DIR':'/workspace/output'}

    def validate_source(self,source):
        path=Path(source)/self.entrypoint
        if path.is_symlink() or not path.is_file(): raise ValueError('Missing reproducible entrypoint: '+self.entrypoint)
        ast.parse(path.read_text())

    def execution_source(self,source,logs):
        target=Path(logs)/'workspace'
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copytree(source,target)
        return target

    def host_worker(self,script,payload,evidence,*,timeout):
        evidence=Path(evidence); evidence.mkdir(parents=True,exist_ok=True)
        atomic(evidence/'request.json',payload)
        result=evidence/'result.json'
        command=[self.opts.get('scoring_python','python3'),str(script),str(evidence/'request.json'),str(result)]
        code=self.runner.process(command,cwd=evidence,env=dict(os.environ),deadline=self.clock.total_deadline,
                                 role='official',log_dir=evidence/'logs',wall_timeout=timeout)
        if code or not result.exists(): raise RuntimeError('Benchmark worker failed; inspect host evidence')
        return read_json(result)
