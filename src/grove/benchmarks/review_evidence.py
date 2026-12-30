"""Small, labelled review excerpts. Original logs remain the audit authority."""
import json
import re
from pathlib import Path

TRACE_BYTES = 120_000


def clip(text, limit):
    data=text.encode()
    if len(data)<=limit: return text
    marker=b'\n[excerpt omitted; original log retained]\n'
    room=max(0,limit-len(marker))
    return (data[:room//2].decode(errors='ignore')+marker.decode()+
            data[-(room-room//2):].decode(errors='ignore')) if room else marker[:limit].decode(errors='ignore')


def peer_reads(events, target):
    """Literal observed read paths only; no dependency or semantic analysis."""
    calls={}; reads=[]
    for event in events:
        key=event.get('toolCallId')
        if event.get('type')=='tool_execution_start': calls[key]=event
        if event.get('type')!='tool_execution_end' or event.get('isError'): continue
        call=calls.get(key,event); name=call.get('toolName'); args=call.get('args',{})
        if name=='read': text=args.get('path','')
        elif name=='bash' and re.search(r'\b(cat|head|tail|sed|grep|rg)\b',args.get('command','')): text=args['command']
        else: continue
        for path,peer in re.findall(r'(/shared/(?:branches|notes)/(b\d{3,})(?:/[^\s\x22\x27;|<>`)]*)?)',text):
            if peer!=target: reads.append({'peer':peer,'path':path,'event':event})
    return reads


def build_trace(root, db, best):
    root=Path(root); bid=best['branch_id']; sections={'target':[],'origin':[],'peers':[]}
    missing=[]; peers=set(); cutoff=best['created_at']
    branch=db.one('SELECT * FROM branches WHERE branch_id=?',(bid,))
    origins=('audit','recombine','replenish') if branch and branch['origin']!='initial' else ('audit','recombine')
    for run in db.rows('SELECT * FROM agent_runs WHERE started_at<=? ORDER BY started_at',(cutoff,)):
        target=run['branch_id']==bid and run['stage'] in ('screen','collaborate')
        if not target and run['stage'] not in origins: continue
        file=Path(run['log_dir'])/'events.jsonl'
        # Supports offline copies without rewriting historical DB paths.
        if not file.exists():
            parts=file.parts
            if 'logs' in parts: file=root/Path(*parts[parts.index('logs'):])
        if not file.exists(): missing.append(str(file)); continue
        events=[]; stamp=run['started_at']; starts={}
        for line in file.open(errors='replace'):
            try: event=json.loads(line)
            except ValueError: continue
            ts=event.get('message',{}).get('timestamp')
            if isinstance(ts,(float,int)): stamp=ts/1000 if ts>1e11 else ts
            # Calls after the frozen submission cannot have influenced it.
            if stamp>cutoff: break
            kind=event.get('type')
            if kind=='tool_execution_start': starts[event.get('toolCallId')]=event
            if kind not in ('message_end','tool_execution_start','tool_execution_end'): continue
            events.append(event)
            if kind=='tool_execution_start': continue
            record={'source':str(file),'time':stamp,'event':event}
            if kind=='tool_execution_end': record['call']=starts.get(event.get('toolCallId'),{})
            sections['target' if target else 'origin'].append(record)
        if target:
            for read in peer_reads(events,bid):
                peers.add(read['peer'])
                sections['peers'].append({'label':'NON-TARGET PEER — observed read; not proof of adoption',
                    'source':str(file),**read})
    return {'target':{'TARGET_BRANCH':bid,'attempt_id':best['attempt_id'],'official_id':best['official_id'],
                     'commit_hash':best['commit_hash'],'submitted_at':cutoff},
            'sections':sections,'referenced_peers':sorted(peers),'missing_logs':missing,
            'scope':'Target history through submission, audit/proposal origin, and actual peer read results. '
                    'Peer behavior is attributable only if used by the target. No recursive dependency inference. '
                    'Indirect/dynamic shell paths may not be detected; frozen target source remains authoritative.'}


def excerpt(trace, *, max_bytes=TRACE_BYTES, focus_start=None, focus_end=None):
    limit=min(max_bytes,TRACE_BYTES)
    header=json.dumps({k:v for k,v in trace.items() if k!='sections'},ensure_ascii=False)
    header=clip(header,min(8000,limit//5))
    sections=trace['sections']; parts=[header]
    # Prefer official attempt window, but retain earlier causal history separately.
    target=sections['target']; focused=[]; earlier=[]
    for record in target:
        t=record['time']
        (focused if (focus_start is None or t>=focus_start) and (focus_end is None or t<=focus_end)
         else earlier).append(record)
    groups=[('TARGET / SCORE_ATTEMPT WINDOW',focused,0.40),
            ('TARGET / EARLIER LINEAGE',earlier,0.25),
            ('NON-TARGET PEERS / ACTUAL READ EXCERPTS',sections['peers'],0.20),
            ('AUDIT AND PROPOSAL ORIGIN / NOT SUBMISSIONS',sections['origin'],0.15)]
    remaining=max(0,limit-len(header.encode())-400)
    for label,records,fraction in groups:
        if not records: continue
        # Bound each event first so a verbose reasoning message cannot erase all tools.
        lines=[clip(json.dumps(r,ensure_ascii=False),8000) for r in records]
        body=clip('\n'.join(lines),int(remaining*fraction))
        parts.append(f'{label} ({len(records)} records; excerpts may be clipped)\n'+body)
    return clip('\n\n'.join(parts),limit)
