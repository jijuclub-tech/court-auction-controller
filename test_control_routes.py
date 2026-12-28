import unittest,tempfile,os,time,sqlite3,pathlib
from unittest.mock import patch
import controller as h
class Routes(unittest.TestCase):
 def test_canary(self):
  with tempfile.TemporaryDirectory() as tmp:
   d=pathlib.Path(tmp)
   with patch.multiple(h,DATA=d,SHOTS=d/'shots',UPDATES=d/'updates',DB_PATH=d/'controller.db'):
    h.init();h.init()
    with h.db() as c:
     c.execute("INSERT INTO collectors(name,status,type,token_hash) VALUES('collector-02','approved','control',?)",(h.th('fixture'),));c.commit()
     h.dispatch_policy.permit(c,'collector-02','START',180,'fixture',int(time.time()))
     mid=h.collector_mailbox.publish(c,dict(target='collector-02',action='REPORT_NOW',request_id='test-route-123'))['id']
    r=h.Handler.__new__(h.Handler);r.headers={'X-Collector-Token':'fixture'}
    def req(route,method='POST',**body):
     r.path='/api/collector/'+route
     r._body=lambda:dict(name='collector-02',**body)
     reply=[];r._json=lambda code,obj:reply.append((code,obj))
     r._route(method);return reply[0]
    self.assertTrue(req('heartbeat',state='waiting')[1]['ok'])
    self.assertEqual(req('updates?name=collector-02','GET')[1]['control_policy']['endpoint'],'vendor')
    self.assertIsNone(req('jobs/claim')[1]['job'])
    self.assertEqual(req('mailbox/poll')[1]['messages'][0]['id'],mid)
    for phase in ('RECEIVED','RUNNING','DONE'):self.assertEqual(req('mailbox/ack',id=mid,status=phase)[1]['status'],phase)
    r.headers={};self.assertEqual(req('mailbox/poll')[0],403)
