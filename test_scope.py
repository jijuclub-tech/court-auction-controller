import unittest,sqlite3,collector_dispatch as d
class Scope(unittest.TestCase):
 def test_queue(self):
  con=sqlite3.connect(':memory:');con.row_factory=sqlite3.Row
  con.execute('create table collectors(name,status,last_seen)')
  d.init(con)
  b=dict(source_id='court',court_id='B000210',case_no='20260130001234',item_no='1',doc_version='v1',doc_type='case_status')
  d.enqueue(con,dict(b,doc_type='registry',priority=100))
  d.enqueue(con,dict(b,source_id='vendor',priority=99))
  d.enqueue(con,dict(b,item_no='0',priority=98))
  job=d.enqueue(con,b)
  j=d.claim(con,'collector-01',case_only=True)
  self.assertEqual(job['job_id'],j['job_id'])
  self.assertEqual(d.ack(con,'collector-01',j)['status'],'ACKED')
  r=dict(j,event_id='event-0001',sha256='a'*64,size_bytes=50,outcome='success')
  self.assertEqual(d.report(con,'collector-01',r)['status'],'REPORTED')
  self.assertEqual(d.report(con,'collector-01',r)['status'],'DUPLICATE_DELIVERY')
  self.assertIsNone(d.claim(con,'collector-01',case_only=True))
  self.assertEqual(d.claim(con,'collector-01')['doc_type'],'registry')
