"""Run locally under the controller service account. No network or command execution."""
import argparse,os,sqlite3,time,json,sys
import collector_mailbox as mailbox,dispatch_policy as policy
def main():
 p=argparse.ArgumentParser()
 p.add_argument('action',choices=['START','STOP','PAUSE','RESUME','EMERGENCY_STOP','REPORT_NOW','NAS_RESCAN','STATUS','DAILY'])
 p.add_argument('target',nargs='?',default='collector-02')
 p.add_argument('--ttl',type=int,default=900)
 p.add_argument('--request-id')
 a=p.parse_args()
 db=sqlite3.connect('file:/var/lib/court-auction-controller/controller.db?mode=rw',uri=True,timeout=10);db.row_factory=sqlite3.Row
 stamp=int(time.time());actor='uid-'+str(os.getuid())
 if a.action=='STATUS':
  print(json.dumps([dict(r) for r in db.execute("SELECT name,status,last_seen,version FROM collectors")]))
 elif a.action=='DAILY':
  with db:policy.daily(db,stamp)
 elif a.action in ('REPORT_NOW','NAS_RESCAN'):
  if not a.request_id:p.error('--request-id required')
  print(mailbox.publish(db,dict(action=a.action,target=a.target,request_id=a.request_id,ttl=a.ttl),actor=actor))
 else:print(policy.permit(db,a.target,a.action,a.ttl,actor,stamp))
if __name__=='__main__':main()
