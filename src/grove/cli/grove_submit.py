"""The client never reads host paths or Git metadata; host binds identity and freezes."""
import argparse
import json
import os
import time
import uuid
import urllib.error
import urllib.request


def main():
    p=argparse.ArgumentParser()
    p.add_argument('-m','--message',required=True)
    p.add_argument('--output-dir')
    p.add_argument('--request-id',default=None,help='Reuse ONLY to retry this same logical submission')
    p.add_argument('--wait',action='store_true')
    args=p.parse_args()
    request_id=args.request_id or uuid.uuid4().hex
    print('request_id='+request_id,flush=True)
    base=os.environ['GROVE_EVAL_URL']
    headers={'Content-Type':'application/json','Authorization':'Bearer '+os.environ['GROVE_EVAL_TOKEN']}
    data=json.dumps({'request_id':request_id,'summary':args.message,'output_dir':args.output_dir}).encode()
    def call(route,payload=None):
        request=urllib.request.Request(base+route,data=payload,headers=headers)
        for retry in range(3):
            try:
                with urllib.request.urlopen(request,timeout=30) as response: return json.load(response)
            except urllib.error.HTTPError as exc:
                raise RuntimeError(exc.read().decode()) from None
            except (urllib.error.URLError,TimeoutError):
                if retry==2: raise
                time.sleep(1)
    try:
        result=call('/submit',data)
        wait=args.wait or os.environ.get('GROVE_STAGE')=='screen'
        while wait and result['status'] in ('queued','running'):
            time.sleep(1); result=call('/attempt/'+result['attempt_id'])
        print(json.dumps(result),flush=True)
        return 0 if result['status'] in ('queued','running','succeeded') else 1
    except Exception as exc:
        print(str(exc),flush=True); return 1


if __name__=='__main__': raise SystemExit(main())
