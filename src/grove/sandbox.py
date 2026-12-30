"""Single process launcher for agents and frozen programs; all containers are siblings."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from .io import atomic
from .processes import identity, terminate


class AgentError(RuntimeError):
    def __init__(self,kind):
        self.kind = kind
        super().__init__('Agent failed: '+kind)


def classify(message,code):
    text = str(message).lower()
    codes = set(re.findall(r'\b(?:http(?:/\d\.\d)?|status(?:_code)?|error|code)["\x27]?\s*[:=]?\s*["\x27]?(\d{3})\b',text))
    if code < 0 or code in (137,143): return 'signal_or_resource'
    if codes & {'401','403'}: return 'auth'
    if '402' in codes or 'insufficient credits' in text: return 'quota'
    if codes & {'429','502','503','504'} or any(s in text for s in ('connection reset','stream closed','server_error')):
        return 'transient_api'
    return 'runtime'


class SandboxRunner:
    def __init__(self,config,db,clock,root):
        self.config,self.db,self.clock,self.root = config,db,clock,Path(root)

    def preflight(self):
        e = self.config['env']
        for p in (e['image'],Path(e['node_root'])/'bin/node',
                  Path(e['pi_modules'])/'@mariozechner/pi-coding-agent/dist/cli.js'):
            if not Path(p).is_file(): raise FileNotFoundError(p)
        if not shutil.which(e['apptainer']): raise FileNotFoundError(e['apptainer'])
        m = self.config['model']
        if 'api.example.com' in m['base_url'] or m['name'] == 'your-model-name':
            raise ValueError('Replace placeholder model.base_url and model.name in your config before running')
        if not os.environ.get(m['api_key_env']): raise ValueError('Configured API key environment variable is missing')

    def container(self,workspace,cpus,mounts,env,command):
        e = self.config['env']
        env=dict(env); mounts=list(mounts)
        if not env.get('HOME'):
            home=Path(workspace)/'.grove-home'; home.mkdir(parents=True,exist_ok=True)
            mounts.append((home,'/home/program','rw')); env['HOME']='/home/program'
        env.setdefault('PATH',str(Path(e['python']).parent)+':/usr/local/bin:/usr/bin:/bin')
        args = ['taskset','-c',','.join(map(str,cpus)),e['apptainer'],'exec']
        if self.config['resources']['enable_gpu']: args += ['--nv']
        args += ['--cleanenv','--containall','--no-mount','home,cwd,hostfs,bind-paths','--pwd','/workspace']
        # Apptainer ignores APPTAINERENV_HOME, and --no-mount home also suppresses
        # --home on older versions. Keep an explicit bind and set HOME inside it.
        if env.get('HOME'):
            homes=[m for m in mounts if m[1]==env['HOME']]
            if len(homes)!=1: raise ValueError('Agent HOME requires one explicit isolated mount')
            command=['/usr/bin/env','HOME='+env['HOME'],*command]
        for source,target,mode in [(workspace,'/workspace','rw'),('/etc/resolv.conf','/etc/resolv.conf','ro'),*mounts]:
            if ':' in str(source) or ',' in str(source): raise ValueError('Unsupported mount path')
            args += ['--bind',f'{source}:{target}:{mode}']
        values = dict(env)
        for name in ('OMP_NUM_THREADS','MKL_NUM_THREADS','OPENBLAS_NUM_THREADS','NUMEXPR_NUM_THREADS'):
            values[name] = str(len(cpus))
        child_env = dict(os.environ)
        child_env['PATH']=str(Path(e['apptainer']).parent)+os.pathsep+child_env.get('PATH','/usr/bin:/bin')
        for name in ('CUDA_VISIBLE_DEVICES','NVIDIA_VISIBLE_DEVICES'):
            if name in os.environ: values[name]=os.environ[name]
        for name,value in values.items():
            if name != 'HOME': child_env['APPTAINERENV_'+name] = str(value)
        # Do not expose host credentials unless this launch specifically requests them.
        return args+[e['image'],*command],child_env

    def process(self,command,*,cwd,env,deadline,role,log_dir,on_line=None,on_start=None,wall_timeout=None,stop_event=None):
        log_dir = Path(log_dir); log_dir.mkdir(parents=True,exist_ok=True)
        process = None
        with (log_dir/'events.jsonl').open('w') as out, (log_dir/'stderr.log').open('w') as err:
            with self.clock.pause_lock:
                if stop_event and stop_event.is_set(): raise AgentError('cancelled')
                if role != 'official' and self.clock.remaining(deadline) <= 0: raise TimeoutError('Research deadline reached')
                process = subprocess.Popen(command,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=err,
                                           text=True,start_new_session=True)
                self.db.execute('INSERT INTO processes VALUES(?,?,?)',(process.pid,identity(process.pid),role))
                try:
                    if on_start: on_start()
                except BaseException:
                    terminate(process.pid); process.wait(); process.stdout.close()
                    self.db.execute('DELETE FROM processes WHERE pid=?',(process.pid,))
                    raise
            errors = []
            def drain():
                last = None
                try:
                    for line in process.stdout:
                        try: event = json.loads(line)
                        except ValueError: event = {}
                        if on_line: on_line(event)
                        if event.get('type') == 'message_update': last = line; continue
                        if event.get('type') == 'message_end': last = None
                        out.write(line); out.flush()
                    if last: out.write(last); out.flush()
                except BaseException as exc: errors.append(exc)
            worker = threading.Thread(target=drain,daemon=True); worker.start()
            start = time.monotonic()
            try:
                while process.poll() is None:
                    if stop_event and stop_event.is_set(): raise AgentError('cancelled')
                    if errors: raise errors[0]
                    if (wall_timeout is not None and time.monotonic()-start >= wall_timeout) or (
                            role != 'official' and self.clock.remaining(deadline) <= 0):
                        raise TimeoutError('Execution deadline reached')
                    time.sleep(.1)
                return process.returncode
            finally:
                terminate(process.pid); process.wait()
                worker.join(timeout=5)
                if worker.is_alive(): raise RuntimeError('Log reader did not stop')
                process.stdout.close()
                self.db.execute('DELETE FROM processes WHERE pid=?',(process.pid,))

    def run(self,role,workspace,prompt,*,cpus,deadline,mounts=(),env=None,branch=None,on_start=None,completion=None,stop_event=None):
        m = self.config['model']
        safe_role = re.sub(r'[^a-zA-Z0-9_-]','_',role)
        home = self.root/'homes'/safe_role
        folder = home/'.pi/agent'; folder.mkdir(parents=True,exist_ok=True)
        sessions = home/'sessions'; sessions.mkdir(exist_ok=True)
        session = self.db.session(role,sessions/'session.jsonl')
        atomic(folder/'models.json',{'providers':{'grove':{
            'baseUrl':m['base_url'],'api':m['api_style'],'apiKey':'GROVE_API_KEY','authHeader':True,
            'models':[{'id':m['name'],'name':m['name'],'reasoning':True,
                       'compat':{'thinkingFormat':m['thinking_format']},
                       'thinkingLevelMap':{'low':'low','high':'high','xhigh':'max'},
                       'input':['text'],'contextWindow':m['context_window'],'maxTokens':m['max_tokens'],
                       'cost':{'input':0,'output':0,'cacheRead':0,'cacheWrite':0}}]}}})
        atomic(folder/'settings.json',{'compaction':{'enabled':True}})
        cli = Path(__file__).parent/'cli'
        binds = [(home,'/home/agent','rw'),(self.config['env']['node_root'],'/opt/node','ro'),
                 (self.config['env']['pi_modules'],'/opt/pi/node_modules','ro'),(cli,'/grove-bin','ro'),*mounts]
        child = {'HOME':'/home/agent','GROVE_API_KEY':os.environ.get(m['api_key_env'],''),
                 'PATH':'/grove-bin:/env/venv/bin:/opt/node/bin:/usr/local/bin:/usr/bin:/bin',**(env or {})}
        for name in ('HTTPS_PROXY','HTTP_PROXY','NO_PROXY','https_proxy','http_proxy','no_proxy'):
            if os.environ.get(name): child[name]=os.environ[name]
        tools='read,write' if role.split('/')[0] in ('rollout','recombine') else 'read,bash,edit,write,grep,find,ls'
        command = ['/opt/node/bin/node','/opt/pi/node_modules/@mariozechner/pi-coding-agent/dist/cli.js',
                   '--print','--mode','json','--provider','grove','--model',m['name'],'--thinking',m['thinking'],
                   '--tools',tools,'--no-extensions','--no-skills',
                   '--no-prompt-templates','--no-context-files','--session','/home/agent/sessions/session.jsonl']
        for retry in range(3):
            if retry and completion and completion(): return
            if self.clock.remaining(deadline) <= 0: raise TimeoutError('Agent budget exhausted')
            rid = uuid.uuid4().hex
            logs = self.root/'logs'/safe_role/rid
            logs.mkdir(parents=True)
            atomic(logs/'input.md',prompt)
            self.db.execute('INSERT INTO agent_runs(run_id,stage,branch_id,status,log_dir,started_at) VALUES(?,?,?,?,?,?)',
                            (rid,role.split('/')[0],branch,'running',str(logs),time.time()))
            usage = {'input':0,'cacheRead':0,'output':0}; failure = []; seen = set()
            def line(event):
                msg = event.get('message') or {}
                if event.get('type') == 'error': failure.append(event.get('error',msg))
                if event.get('type') != 'message_end' or msg.get('role') != 'assistant': return
                if msg.get('errorMessage'): failure.append(msg['errorMessage'])
                uid = msg.get('responseId') or json.dumps(msg,sort_keys=True)
                if uid in seen: return
                seen.add(uid)
                for key in usage: usage[key] += msg.get('usage',{}).get(key,0) or 0
                self.db.execute('UPDATE agent_runs SET tokens_in=?,tokens_cached=?,tokens_out=? WHERE run_id=?',
                                (usage['input'],usage['cacheRead'],usage['output'],rid))
            args,environment = self.container(workspace,cpus,binds,child,command+[prompt])
            state,kind,code = 'failed',None,None
            try:
                code = self.process(args,cwd=workspace,env=environment,deadline=deadline,role=role,
                                    log_dir=logs,on_line=line,on_start=on_start,stop_event=stop_event)
                if code or failure:
                    if completion and completion(): state='completed'; return
                    detail = failure[-1] if failure else (logs/'stderr.log').read_text()[-8000:]
                    kind = classify(detail,code)
                    raise AgentError(kind)
                state='completed'; return
            except TimeoutError:
                state='timed_out'; kind='timeout'; raise
            except AgentError as exc:
                kind=exc.kind
                if kind=='cancelled': state='cancelled'
                if kind != 'transient_api' or retry == 2: raise
                prompt = 'Continue the same task after a transient API interruption. Use the existing files and session.'
            finally:
                self.db.execute('UPDATE agent_runs SET status=?,exit_code=?,error_kind=?,tokens_in=?,tokens_cached=?,tokens_out=?,finished_at=? WHERE run_id=?',
                                (state,code,kind,usage['input'],usage['cacheRead'],usage['output'],time.time(),rid))

    def program(self,source,command,*,cpus,mounts,env,deadline,logs):
        args,child = self.container(source,cpus,mounts,env,command)
        code = self.process(args,cwd=source,env=child,deadline=deadline,role='evaluation',log_dir=logs)
        if code: raise RuntimeError('Frozen program failed; inspect evaluation logs')
