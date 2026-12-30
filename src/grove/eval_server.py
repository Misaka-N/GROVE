"""Authenticated host gateway: immutable submission identity and branch FIFO queues."""
import concurrent.futures
import hmac
import json
import math
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from .io import atomic, contained, freeze_tree


class EvalServer:
    def __init__(self,db,clock,workspace,adapter,runner,config,slots):
        self.db,self.clock,self.workspace,self.adapter,self.runner = db,clock,workspace,adapter,runner
        self.config,self.slots = config,slots
        self.lock = threading.RLock()
        self.official_lock = threading.RLock()
        self.tokens,self.pools,self.futures = {},{},{}
        self.limit = threading.Semaphore(config['resources']['eval_workers'])
        outer = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def reply(self,status,data):
                payload=json.dumps(data,allow_nan=False).encode()
                self.send_response(status); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(payload))); self.end_headers()
                try: self.wfile.write(payload)
                except (BrokenPipeError,ConnectionResetError): pass
            def handle_request(self,post):
                try:
                    token=self.headers.get('Authorization','').removeprefix('Bearer ')
                    with outer.lock: binding=outer.tokens.get(token)
                    if not binding: return self.reply(401,{'error':'Invalid submission credential'})
                    if post:
                        length=int(self.headers.get('Content-Length',0))
                        if length <= 0 or length > 65536: raise ValueError('Invalid request size')
                        if self.path != '/submit': return self.reply(404,{'error':'Unknown route'})
                        data=json.loads(self.rfile.read(length))
                        row=outer.submit(binding,data)
                    else:
                        aid=self.path.removeprefix('/attempt/')
                        row=outer.db.one('SELECT * FROM attempts WHERE attempt_id=? AND branch_id=?',(aid,binding['branch']))
                        if not row: return self.reply(404,{'error':'Unknown attempt'})
                    self.reply(200,outer.public(row))
                except (ValueError,RuntimeError,TimeoutError) as exc:
                    self.reply(409,{'error':str(exc)})
                except Exception:
                    self.reply(500,{'error':'Host submission failed; inspect host evidence'})
            def do_POST(self): self.handle_request(True)
            def do_GET(self): self.handle_request(False)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)

    def start(self): self.thread.start()

    def issue(self,branch,step,stage,deadline,cpus):
        token=secrets.token_urlsafe(32)
        with self.lock: self.tokens[token]={'branch':branch,'step':step,'stage':stage,'deadline':deadline,'cpus':cpus}
        return {'GROVE_EVAL_URL':f'http://127.0.0.1:{self.server.server_port}',
                'GROVE_EVAL_TOKEN':token,'GROVE_BRANCH_ID':branch,'GROVE_STAGE':stage}

    def revoke(self,token):
        with self.lock: self.tokens.pop(token,None)

    @staticmethod
    def public(row):
        return {k:row[k] for k in ('attempt_id','status','score','metrics_json','summary')}

    def submit(self,binding,data):
        request=data.get('request_id')
        if not isinstance(request,str) or not 8 <= len(request) <= 128: raise ValueError('Missing request identity')
        with self.lock:
            old=self.db.one('SELECT * FROM attempts WHERE request_id=?',(request,))
            if old:
                if old['step_id'] != binding['step']: raise ValueError('Request belongs to another step')
                return old
            if self.clock.remaining(binding['deadline']) <= 0: raise TimeoutError('Submission deadline reached')
            if self.db.one("SELECT attempt_id FROM attempts WHERE status='uncertain'"):
                raise RuntimeError('Official result uncertain; reconcile before new submissions')
            step=self.db.one('SELECT * FROM steps WHERE step_id=?',(binding['step'],))
            if not step or step['status'] != 'running': raise ValueError('Step is not running')
            if binding['stage']=='screen':
                limit=self.config['budget']['max_screen_success_per_step']
                # Reserve in-flight slots under the submission lock. Failed scores free them.
                counts=self.db.one("""SELECT COUNT(*) used, COUNT(CASE WHEN status='succeeded' THEN 1 END) accepted
                    FROM attempts WHERE step_id=? AND status IN ('queued','running','succeeded')""",(binding['step'],))
                if counts['accepted']>=limit:
                    raise ValueError(f'Screening step already has {counts["accepted"]} accepted submission(s) (limit={limit}). '
                                     'Update NOTES.md and finish this step. Tune in a later round or collaboration.')
                if counts['used']>=limit:
                    raise ValueError('Screening evaluation pending. Wait for its receipt before retrying.')
            aid=uuid.uuid4().hex
            evidence=self.workspace.root/'evidence'/aid
            evidence.mkdir(parents=True)
            commit=self.workspace.commit(binding['branch'],data.get('summary') or 'Research submission')
            source_hash=self.workspace.snapshot(commit,evidence/'source')
            self.adapter.validate_source(evidence/'source')
            output_hash=None
            output=data.get('output_dir')
            if binding['stage']=='screen':
                if not isinstance(output,str): raise ValueError('Screening requires --output-dir')
                if output.startswith('/workspace/'): output=output[len('/workspace/'):]
                if Path(output).is_absolute(): raise ValueError('Output must be inside this branch workspace')
                source=contained(self.workspace.branch(binding['branch']),output)
                output_hash=freeze_tree(source,evidence/'output')
                if not any((evidence/'output').iterdir()): raise ValueError('Empty output is not a submission')
                duplicate=self.db.one("SELECT * FROM attempts WHERE branch_id=? AND source_sha256=? AND output_sha256=? AND status='succeeded'",(binding['branch'],source_hash,output_hash))
                if duplicate: raise ValueError('ReusedSubmission: old score remains valid, but is not a new step result')
            elif output is not None: raise ValueError('Collaboration submits source; omit --output-dir')
            self.db.execute('''INSERT INTO attempts(attempt_id,request_id,step_id,branch_id,stage,commit_hash,
                source_sha256,output_sha256,status,phase,summary,evidence_dir,deadline,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (aid,request,binding['step'],binding['branch'],binding['stage'],commit,source_hash,output_hash,
                 'queued','outputs_ready' if output else 'queued',str(data.get('summary',''))[:2000],str(evidence),binding['deadline'],time.time()))
            self.enqueue(aid,binding['cpus'])
            self.workspace.refresh()
            return self.db.one('SELECT * FROM attempts WHERE attempt_id=?',(aid,))

    def enqueue(self,aid,cpus):
        row=self.db.one('SELECT * FROM attempts WHERE attempt_id=?',(aid,))
        with self.lock:
            if aid in self.futures: return self.futures[aid]
            pool=self.pools.setdefault(row['branch_id'],concurrent.futures.ThreadPoolExecutor(max_workers=1))
            future=pool.submit(self.evaluate,aid,cpus)
            self.futures[aid]=future
            return future

    def evaluate(self,aid,cpus):
        with self.limit:
            a=self.db.one('SELECT * FROM attempts WHERE attempt_id=?',(aid,))
            try:
                if self.clock.remaining(a['deadline']) <= 0: raise TimeoutError('Queued evaluation expired before starting')
                self.db.execute("UPDATE attempts SET status='running' WHERE attempt_id=?",(aid,))
                root=Path(a['evidence_dir'])
                if a['stage']=='collaborate':
                    self.db.execute("UPDATE attempts SET phase='executing' WHERE attempt_id=?",(aid,))
                    execution_deadline=min(a['deadline'],self.clock.now()+self.config['budget']['eval_timeout_seconds'])
                    self.adapter.execute(root/'source',root/'output',cpus,execution_deadline,root/'execution')
                    self.db.execute("UPDATE attempts SET phase='outputs_ready',independently_executed=1 WHERE attempt_id=?",(aid,))
                if self.clock.remaining(a['deadline']) <= 0: raise TimeoutError('Research ended before scoring admission')
                result=self.adapter.evaluate(a,root/'output',self.official_lock)
                score=result.get('score')
                if score is not None and (isinstance(score,bool) or not math.isfinite(score)): raise ValueError('Nonfinite score')
                # Receipt is durable before the database transition; recovery can replay it.
                atomic(root/'receipt.json',result)
                self.accept(aid,result)
            except Exception as exc:
                current=self.db.one('SELECT * FROM attempts WHERE attempt_id=?',(aid,))
                status='uncertain' if current['phase']=='official_requesting' else 'failed'
                self.db.execute('UPDATE attempts SET status=?,metrics_json=?,finished_at=? WHERE attempt_id=?',
                                (status,json.dumps({'error':str(exc)}),time.time(),aid))
            finally:
                self.workspace.refresh()

    def accept(self,aid,result):
        self.db.execute('UPDATE attempts SET status=?,phase=?,score=?,official_id=?,metrics_json=?,finished_at=? WHERE attempt_id=?',
                        ('succeeded' if result.get('score') is not None else 'failed','scored',result.get('score'),
                         result.get('official_id'),json.dumps(result,allow_nan=False),time.time(),aid))

    def pending(self,branch=None):
        sql="SELECT * FROM attempts WHERE status IN ('queued','running')"
        return self.db.rows(sql+(' AND branch_id=?' if branch else ''),(branch,) if branch else ())

    def wait(self,branch=None):
        with self.lock:
            futures=[f for aid,f in self.futures.items() if not branch or self.db.one('SELECT branch_id FROM attempts WHERE attempt_id=?',(aid,))['branch_id']==branch]
        for future in futures: future.result()

    def close(self):
        self.server.shutdown(); self.server.server_close()
        for pool in self.pools.values(): pool.shutdown(wait=True)
