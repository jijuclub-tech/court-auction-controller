import pathlib, sqlite3, tempfile, unittest, contextlib
import server_sync as s

class Handler:
    def __init__(self, path):
        self.path=path
        self.headers={'X-Sync-Token':'synthetic-test-key'}
        self.response=None
    @contextlib.contextmanager
    def db_module(self):
        c=sqlite3.connect(self.path)
        c.row_factory=sqlite3.Row
        try:
            with c: yield c
        finally: c.close()
    def _json(self, code, body):
        self.response=(code,body)
        return self.response

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.h=Handler(pathlib.Path(self.tmp.name)/'test.sqlite')
        self.addCleanup(setattr,s,'SYNC_TOKEN',s.SYNC_TOKEN)
        s.SYNC_TOKEN='synthetic-test-key'
        with self.h.db_module() as c: s.init(c)
    def ev(self,id='event-001',value=1,entity='a'):
        p={'value':value}
        return dict(event_id=id,event_type='auction_fact_event',entity_key=entity,payload=p,payload_sha256=s._sha(p))
    def push(self,events,cursor):
        return s._push(self.h,dict(peer_id='main-server',origin_id='main-server',events=events,cursor=cursor))
    def ack(self,cursor,digest):
        return s._ack(self.h,dict(peer_id='main-server',cursor=cursor,batch_sha256=digest))
    def state(self):
        with self.h.db_module() as c:
            return c.execute('select * from sync_peer_state').fetchone()
    def count(self):
        with self.h.db_module() as c:
            return c.execute('select count(*) from sync_inbox').fetchone()[0]
    def test_ack_future_no_events(self):
        self.assertEqual(self.ack(100,s._sha([]))[0],409)
        self.assertEqual(self.state()['last_outbound_cursor'],0)
    def test_ack_future_existing_events(self):
        with self.h.db_module() as c: s.enqueue(c,'auction_schedule_item','1',{'a':1})
        s._pull(self.h,{'after':'0','limit':'100'})
        batch=self.h.response[1]
        self.assertEqual(self.ack(999,batch['batch_sha256'])[0],409)
        self.assertEqual(self.state()['last_outbound_cursor'],0)
    def test_same_batch_conflict(self):
        self.assertEqual(self.push([self.ev(value=1),self.ev(value=2)],1)[0],409)
        self.assertEqual(self.count(),0)
    def test_identity_conflict(self):
        self.assertEqual(self.push([self.ev(entity='a')],1)[0],200)
        self.assertEqual(self.push([self.ev(entity='b')],1)[0],409)
        self.assertEqual(self.count(),1)
    def test_old_cursor(self):
        self.assertEqual(self.push([self.ev()],5)[0],200)
        self.assertEqual(self.push([],2)[0],409)
        self.assertEqual(self.state()['last_inbound_cursor'],5)
    def test_normal_replay(self):
        with self.h.db_module() as c: s.enqueue(c,'auction_schedule_item','1',{'a':1})
        s._pull(self.h,{'after':'0','limit':'100'})
        batch=self.h.response[1]
        self.assertEqual(self.ack(batch['cursor'],batch['batch_sha256'])[0],200)
        self.assertEqual(self.ack(batch['cursor'],batch['batch_sha256'])[0],200)
        self.assertEqual(self.push([self.ev()],1)[0],200)
        self.assertEqual(self.push([self.ev()],1)[0],200)
        self.assertEqual(self.count(),1)
    def test_wrong_token(self):
        self.h.headers={}
        self.assertEqual(self.push([self.ev()],1),None)
        self.assertEqual(self.h.response[0],403)
        self.assertEqual(self.count(),0)
    def pull_at(self, after, limit=100):
        s._pull(self.h, {'after':str(after),'limit':str(limit)})
        self.assertEqual(self.h.response[0],200)
        return self.h.response[1]
    def ack_range(self, after, batch, digest=None):
        return s._ack(self.h,dict(peer_id='main-server',from_cursor=after,
            cursor=batch['cursor'],batch_sha256=batch['batch_sha256'] if digest is None else digest))
    def seed(self,n):
        with self.h.db_module() as c:
            for i in range(n): s.enqueue(c,'auction_schedule_item',str(i),{'a':i})
    def test_overlap_after_lost_ack_and_new_event(self):
        self.seed(1)
        first=self.pull_at(0)
        self.assertEqual(self.ack_range(0,first)[0],200)
        with self.h.db_module() as c: s.enqueue(c,'auction_schedule_item','new',{'a':'new'})
        overlap=self.pull_at(0)
        self.assertEqual(self.ack_range(0,overlap)[0],200)
        self.assertEqual(self.state()['last_outbound_cursor'],overlap['cursor'])
    def test_history_replay_preserves_progress(self):
        self.seed(3)
        all_rows=self.pull_at(0)
        self.assertEqual(self.ack_range(0,all_rows)[0],200)
        older=self.pull_at(0,1)
        self.assertEqual(self.ack_range(0,older)[0],200)
        self.assertEqual(self.state()['last_outbound_cursor'],all_rows['cursor'])
        self.assertEqual(self.ack_range(0,older,'bad')[0],409)
    def test_range_does_not_skip_prior_rows(self):
        self.seed(3)
        later=self.pull_at(1)
        self.assertEqual(self.ack_range(1,later)[0],409)
        self.assertEqual(self.state()['last_outbound_cursor'],0)
    def test_range_bad_digest_and_future(self):
        self.seed(2)
        first=self.pull_at(0,1)
        self.assertEqual(self.ack_range(0,first)[0],200)
        both=self.pull_at(0)
        self.assertEqual(self.ack_range(0,both,'bad')[0],409)
        self.assertEqual(self.ack_range(0,dict(both,cursor=999))[0],409)
        self.assertEqual(self.state()['last_outbound_cursor'],first['cursor'])
    def test_range_empty_only_at_current_cursor(self):
        self.seed(1)
        b=self.pull_at(0)
        self.assertEqual(self.ack_range(0,b)[0],200)
        self.assertEqual(self.ack_range(0,dict(cursor=0,batch_sha256=s._sha([])))[0],409)
        self.assertEqual(self.ack_range(1,self.pull_at(1))[0],200)
    def test_range_invalid_start_is_rejected(self):
        self.seed(1)
        b=self.pull_at(0)
        for start in [-1,True,2,"0"]:
            self.assertIn(self.ack_range(start,b)[0],(400,409))
        self.assertEqual((self.state() or {'last_outbound_cursor':0})['last_outbound_cursor'],0)

if __name__=='__main__': unittest.main(verbosity=2)
