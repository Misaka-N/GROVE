"""Host-only Git metadata and immutable evidence; agents never mount the common repo."""
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
from pathlib import Path
from .io import atomic, digest_tree


class Workspace:
    def __init__(self, root, db, direction='maximize'):
        self.root, self.db, self.direction = Path(root).resolve(), db, direction
        self.lock = threading.RLock()
        self.repo = self.root/'repo'
        self.shared = self.root/'shared'
        self.shared.mkdir(parents=True,exist_ok=True)
        if not self.repo.exists():
            self.repo.mkdir()
            self.git(self.repo,'init','-q')
            self.git(self.repo,'config','user.name','GROVE')
            self.git(self.repo,'config','user.email','grove@localhost')
            atomic(self.repo/'.gitignore', '.grove/\noutput/\noutputs/\nvalidation_predictions/\npredictions/\n*.pt\n*.pth\n*.ckpt\n*.onnx\n__pycache__/\n.cache/\nNOTES.md\nREVIEW.md\nCONVERGED.md\n')
            self.git(self.repo,'add','.')
            self.git(self.repo,'commit','-qm','Initialize scientific workspace')
            self.db.put('base_commit',self.git(self.repo,'rev-parse','HEAD'))

    @staticmethod
    def git(path,*args):
        return subprocess.check_output(['git','-C',str(path),*args],text=True,stderr=subprocess.PIPE).strip()

    def branch(self,bid):
        if not re.fullmatch(r'b\d{3,}',bid): raise ValueError('Invalid branch ID')
        return self.root/'worktrees'/bid

    def add(self,bid,group,origin,method):
        with self.lock:
            target = self.branch(bid)
            if not target.exists():
                target.parent.mkdir(exist_ok=True)
                self.git(self.repo,'worktree','add','-b','screen/'+bid,str(target),self.db.get('base_commit'))
                atomic(target/'METHOD.md',method)
                self.commit(bid,'Record method')
            self.db.execute('INSERT OR IGNORE INTO branches(branch_id,group_id,origin,created_at) VALUES(?,?,?,?)',
                            (bid,group,origin,time.time()))
            (self.shared/'notes'/bid).mkdir(parents=True,exist_ok=True)
            (self.root/'views'/bid).mkdir(parents=True,exist_ok=True)
            (target/'.grove').mkdir(exist_ok=True)

    def commit(self,bid,message):
        with self.lock:
            path = self.branch(bid)
            for p in path.rglob('*'):
                if p.is_symlink(): raise ValueError('Submission workspace contains a symlink')
            self.git(path,'add','-A')
            if self.git(path,'status','--porcelain'):
                self.git(path,'commit','-qm',message[:1000])
            return self.git(path,'rev-parse','HEAD')

    def snapshot(self,commit,target):
        target = Path(target)
        target.mkdir(parents=True)
        archive = target.parent/(target.name+'.tar')
        with archive.open('wb') as f:
            subprocess.run(['git','-C',str(self.repo),'archive',commit],stdout=f,check=True)
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                if member.issym() or member.islnk() or not (member.isdir() or member.isfile()):
                    raise ValueError('Unsupported Git archive entry')
                (target/member.name).resolve().relative_to(target.resolve())
            for member in tar.getmembers():
                destination=target/member.name
                if member.isdir(): destination.mkdir(parents=True,exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    with tar.extractfile(member) as source, destination.open('wb') as out:
                        shutil.copyfileobj(source,out)
                    destination.chmod(member.mode & 0o777)
        archive.unlink()
        return digest_tree(target)

    def promote(self,bid,attempt):
        with self.lock:
            path = self.branch(bid)
            if self.git(path,'branch','--show-current') == 'collab/'+bid: return
            self.commit(bid,'Preserve unfinished screening work (not a scored result)')
            # Runtime artifacts and notes are preserved outside the executable tree.
            archive = self.root/'preserved'/bid
            archive.mkdir(parents=True,exist_ok=True)
            ignored = self.git(path,'ls-files','--others','--ignored','--exclude-standard','-z')
            for name in ignored.split('\0'):
                if not name or name.startswith('.grove/'): continue
                src = path/name
                if not src.exists(): continue
                dst = archive/name
                dst.parent.mkdir(parents=True,exist_ok=True)
                shutil.move(str(src),str(dst))
            self.git(path,'checkout','-b','collab/'+bid,attempt['commit_hash'])
            if self.git(path,'status','--porcelain'): raise RuntimeError('Promotion left dirty tracked source')
            if (archive/'NOTES.md').exists(): shutil.copy2(archive/'NOTES.md',path/'NOTES.md')
            atomic(path/'REVIEW.md',f"Selected screening attempt: {attempt['attempt_id']}. Runtime weights from other versions are not inherited. Recreate required outputs from the public data.\n")

    def refresh(self):
        with self.lock:
            board = ['# Objective results','Scores are host records; notes are agent claims.']
            queue = ['# Evaluation queue']
            global_history = ['# All branch histories']
            for branch in self.db.rows('SELECT * FROM branches ORDER BY branch_id'):
                bid = branch['branch_id']
                lines = [f"# {bid} — {branch['status']}",self.branch(bid).joinpath('METHOD.md').read_text()]
                for step in self.db.rows('SELECT * FROM steps WHERE branch_id=? ORDER BY step_id',(bid,)):
                    attempts = self.db.rows('SELECT * FROM attempts WHERE step_id=? ORDER BY created_at',(step['step_id'],))
                    lines.append(f"\n{step['stage']} step {step['step_num']}: {step['status']}; error={step['error_summary'] or 'none'}")
                    if not attempts: lines.append('No new score for this step.')
                    for a in attempts:
                        lines.append(f"- {a['attempt_id']}: {a['status']}; score={a['score']}; {a['metrics_json'] or ''}")
                        atomic(self.root/'views'/bid/'evals'/(a['attempt_id']+'.md'),a)
                        queue.append(f"- {bid} {a['attempt_id']}: {a['status']}")
                best = self.db.best(bid,self.direction)
                lines.append('\nHistorical best: '+(f"{best['score']} ({best['attempt_id']})" if best else 'none'))
                text = '\n'.join(lines)+'\n'
                atomic(self.root/'views'/bid/'SCORES.md',text)
                global_history.append(text)
                board.append(f"- {bid}: {best['score'] if best else 'no score'}; {branch['status']}")
                peer = self.shared/'branches'/bid
                peer.mkdir(parents=True,exist_ok=True)
                atomic(peer/'SCORES.md',text)
                notes = self.branch(bid)/'NOTES.md'
                if notes.exists(): atomic(peer/'NOTES.md',notes.read_text())
                latest = self.db.one('SELECT * FROM attempts WHERE branch_id=? ORDER BY created_at DESC LIMIT 1',(bid,))
                if latest:
                    source = Path(latest['evidence_dir'])/'source'
                    immutable = peer/latest['attempt_id']
                    if source.exists() and not immutable.exists(): shutil.copytree(source,immutable)
                    atomic(peer/'LATEST.md',latest['attempt_id']+'\n')
            atomic(self.shared/'leaderboard.md','\n'.join(board)+'\n')
            atomic(self.shared/'queue.md','\n'.join(queue)+'\n')
            atomic(self.shared/'global_history.md','\n'.join(global_history)+'\n')
