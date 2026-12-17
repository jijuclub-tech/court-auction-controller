"""Grok-side CLI and Python API. Polling alone never acknowledges a job."""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def call(op, **payload):
    origin = os.environ['GROK_CONTROLLER'].rstrip('/')
    u = urllib.parse.urlsplit(origin)
    if (u.scheme != 'https' and not (u.scheme=='http' and u.hostname=='127.0.0.1')) or not u.hostname or u.username is not None or u.path or u.query or u.fragment:
        raise ValueError('HTTPS controller origin required')
    if op not in ('poll','ack','result'):
        raise ValueError('invalid operation')
    headers = {'Content-Type':'application/json','X-Grok-Token':os.environ['GROK_DIRECT_TOKEN']}
    if os.getenv('CF_ACCESS_CLIENT_ID'):
        headers.update({'CF-Access-Client-Id':os.environ['CF_ACCESS_CLIENT_ID'],
                        'CF-Access-Client-Secret':os.environ['CF_ACCESS_CLIENT_SECRET']})
    req = urllib.request.Request(origin+'/api/bot/direct/'+op,json.dumps(payload).encode(),headers)
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=12) as response:
        doc = json.load(response)
        if doc.get('ok') is not True:
            raise ValueError('unexpected response')
        return doc


def process_once(handle):
    """Call from the designated bot. An uncertain ACK is never auto-replayed."""
    for job in call('poll')['jobs']:
        if job['status'] != 'PENDING':
            continue
        receipt = call('ack', id=job['id'])
        if not receipt['first']:
            continue
        try:
            status, result = handle(job['id'], job['action'], job['target'])
            if status not in ('DONE','FAILED','BLOCKED') or not isinstance(result,str) or not result.strip():
                raise ValueError('invalid handler response')
        except Exception as exc:
            status, result = 'FAILED', 'handler error: '+type(exc).__name__
        call('result', id=job['id'], status=status, result=result[:1000])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('op',choices=['poll','watch','ack','result'])
    parser.add_argument('id',nargs='?')
    parser.add_argument('status',nargs='?',choices=['DONE','FAILED','BLOCKED'])
    args = parser.parse_args()
    if args.op=='watch':
        while True:
            try:
                doc = call('poll')
                if doc['jobs']:
                    print(json.dumps(doc,ensure_ascii=False),flush=True)
            except (OSError,ValueError) as exc:
                print('poll failed',type(exc).__name__,file=sys.stderr,flush=True)
            time.sleep(60)
    data = {}
    if args.op in ('ack','result'):
        if not args.id:
            parser.error('job id required')
        data['id']=args.id
    if args.op=='result':
        if not args.status:
            parser.error('status required')
        data.update(status=args.status,result=sys.stdin.read(1001).strip())
    print(json.dumps(call(args.op,**data),ensure_ascii=False))


if __name__=='__main__':
    main()
