import sqlite3,unittest,datetime as dt
import dispatch_policy as d,collector_dispatch as queue,collector_mailbox as m
class Policy(unittest.TestCase):
 def setUp(self):
  self.c=c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
  c.execute('CREATE TABLE collectors(name,type,status,token_hash)')
  c.executemany("INSERT INTO collectors VALUES(?,'control','approved','x')",[(f'collector-0{i}',) for i in range(1,10)])
  d.init(c);queue.init(c);m.init(c)
 def test_permit(self):
  c=self.c
  self.assertFalse(d.policy(c,d.LG,60)['enabled'])
  self.assertEqual(len(d.permit(c,'EXTERNAL','START',60,'me',60)),5)
  self.assertTrue(d.policy(c,'collector-03',61)['enabled'])
  self.assertFalse(d.policy(c,'collector-03',120)['enabled'])
  d.permit(c,d.LG,'EMERGENCY_STOP',60,'me',60)
  with self.assertRaises(ValueError):d.permit(c,d.LG,'RESUME',60,'me',61)
 def test_due(self):
  c=self.c;t=int(dt.datetime(2026,12,16,7,tzinfo=d.KST).timestamp())
  d.daily(c,t-1);self.assertEqual(c.execute('select count(*) from policy_orders').fetchone()[0],0)
  d.daily(c,t);d.daily(c,t);self.assertEqual(len(c.execute('select * from policy_orders').fetchall()),1)
  self.assertIn('2026-12-15',c.execute('select body from policy_orders').fetchone()[0])
  self.assertEqual({d.policy(c,d.LG,t+3600*i)['active_vendor'] for i in range(3)},set(d.VENDORS))
 def test_regions(self):
  self.assertEqual([d.assign(x) for x in ['대전','세종','충남','서울','강원']],['ggi']*3+['auction1','dooin'])
  b=dict(source_id='court',region='서울',court_id='B000210',case_no='2026타경123',item_no='1',reason='failed',received=['registry'])
  for i in [1,1,2,2]:d.failure(self.c,'collector-03',dict(b,event_id=str(i)))
  self.assertEqual([x[0] for x in self.c.execute('select target from policy_orders')],[d.LG,d.LG])
 def test_expiration(self):
  r=m.publish(self.c,dict(request_id='request-123',target='EXTERNAL',action='REPORT_NOW',ttl=5),10)
  self.assertEqual(len(r['recipients']),5)
  self.assertEqual(len(m.poll(self.c,'collector-04',{},14)),1)
  self.assertFalse(m.poll(self.c,'collector-04',{},15))
  with self.assertRaises(ValueError):m.ack(self.c,'collector-04',dict(id=r['id'],status='RUNNING'),16)
