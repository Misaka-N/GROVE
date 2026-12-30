"""Host worker delegates metric aggregation and review policy to pinned NatureBench."""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path


def save(path,value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+'.tmp')
    with temporary.open('w') as f:
        json.dump(value,f,ensure_ascii=False,allow_nan=False); f.flush(); os.fsync(f.fileno())
    os.replace(temporary,path)


def score(p):
    import eval_service as official
    journal=Path(p['journal']); journal.mkdir(parents=True,exist_ok=True)
    records=[json.loads(f.read_text()) for f in sorted(journal.glob('attempt-*.json'))]
    old=[r for r in records if r['request_id']==p['request_id']]
    if old: return old[0]['result']
    tracker=official.ScoreTracker()
    _,issues=tracker.register_task(p['task'],Path(p['package']))
    if issues: raise ValueError('Official metadata registration failed: '+repr(issues))
    state=tracker.get_task(p['task'])
    for r in records:
        item=r['result']
        state.record(official.SubmissionRecord(item['official_id'],item.get('raw_scores',{}),
                                              item.get('per_instance_improvement',{}),item['score']))
    # Use the official evaluator and normalization verbatim, including missing-instance penalties.
    raw=official.run_evaluator(Path(p['package']),Path(p['output']))
    per,aggregate=official._compute_improvements(raw,state.primary_table)
    number=len(state.submissions)+1
    state.record(official.SubmissionRecord(number,raw,per,aggregate))
    result={'score':aggregate,'official_id':number,'raw_scores':raw,
            'per_instance_improvement':per,'metric':'aggregate_improvement','direction':'maximize'}
    save(journal/f'attempt-{number:06d}.json',{'request_id':p['request_id'],'result':result,'timestamp':time.time()})
    return result


def judge(p):
    from agent.adapter import AgentAdapter,REGISTRY
    import judge_core.runner as runner
    from judge_core.policy import JUDGE_SYSTEM
    view=Path(p['view']); model=p['model']
    class GroveAdapter(AgentAdapter):
        name='grove'
        def system_prompt(self,ctx): return ctx.system_prompt
        def build_command(self,ctx): raise RuntimeError('Review evidence only')
        def transcript_path(self,path): return path/'trace.json'
        def excerpt_transcript(self,path,**kwargs):
            try: from .review_evidence import excerpt
            except ImportError: from review_evidence import excerpt
            return excerpt(json.loads(path.read_text()),**kwargs)
    if not REGISTRY.has('grove'): REGISTRY.register(GroveAdapter())
    lines=[]
    for file in sorted(Path(p['journal']).glob('attempt-*.json')):
        record=json.loads(file.read_text()); r=record['result']
        lines.append(json.dumps({'type':'success','attempt':r['official_id'],'timestamp':record['timestamp'],
                                'aggregate_improvement':r['score'],'raw_scores':r['raw_scores'],
                                'per_instance_improvement':r['per_instance_improvement']}))
    (view/'submissions.jsonl').write_text('\n'.join(lines)+'\n')
    save(view.parent/'run_summary.json',{'results':[{'task_name':p['task'],'best_attempt':p['best']['official_id'],
                                                  'best_aggregate_improvement':p['best']['score']}]})
    def call(prompt,**kwargs):
        payload={'model':model.get('judge_model',model['name']),'instructions':JUDGE_SYSTEM,'input':prompt,
                 'reasoning':{'effort':model['thinking']},'max_output_tokens':16384}
        save(view/'judge-request.json',payload)
        request=urllib.request.Request(model['base_url'].rstrip('/')+'/responses',data=json.dumps(payload).encode(),
            headers={'Authorization':'Bearer '+os.environ[model['api_key_env']],'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(request,timeout=300) as response: result=json.load(response)
            save(view/'judge-response.json',result); save(view/'usage.json',result.get('usage',{}))
            text=''.join(part.get('text','') for item in result.get('output',[]) for part in item.get('content',[]) if part.get('type')=='output_text')
            return True,text
        except Exception as exc: return False,'Judge request failed: '+type(exc).__name__
    runner.call_judge=call
    return runner.judge_task(p['task'],view,agent_name='grove',model=model.get('judge_model',model['name']),
                             base_url=model['base_url'],api_key=os.environ[model['api_key_env']],task_problem_dir=Path(p['package'])/'problem')


if __name__=='__main__':
    payload=json.loads(Path(sys.argv[1]).read_text())
    sys.path.insert(0,payload['source'])
    save(sys.argv[2],score(payload) if payload['action']=='score' else judge(payload))
