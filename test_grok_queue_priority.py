"""Isolated direct mailbox regression tests; no network or production DB."""
import sqlite3
import unittest
import grok_direct as gd

class QueuePriority(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
          CREATE TABLE mailbox_messages(id TEXT PRIMARY KEY,action TEXT);
          CREATE TABLE mailbox_deliveries(id TEXT,name TEXT,status TEXT,at INTEGER);
          CREATE TABLE collectors(name TEXT,status TEXT);
        """)
        gd.init(self.db)
    def op(self,path,data,stamp=2000):
        with self.db:
            return gd.process(self.db,path,data,stamp)
    def seed(self, status, count, ack=1000):
        with self.db:
            for i in range(count):
                self.db.execute("INSERT INTO grok_jobs(id,target,action,status,created,ack) VALUES(?,?,?,?,?,?)",
                  (f'{status}-{i}',f'{status}-{i}','CHECK_CONNECTION',status,900,ack if status=='ACK' else None))
    def test_pending_not_starved(self):
        self.seed('ACK',125)
        self.op(gd.ADMIN,{'target':'fleet','action':'CHECK_STALL'})
        jobs=self.op(gd.BOT+'poll',{})['jobs']
        self.assertEqual(len(jobs),100)
        self.assertEqual(jobs[0]['status'],'PENDING')
        self.assertEqual(jobs[0]['target'],'fleet')
    def test_overdue_counts_full_queue(self):
        self.seed('ACK',125)
        self.seed('PENDING',2)
        d=self.op(gd.ADMIN,None)
        self.assertEqual((d['pending_count'],d['ack_count'],d['overdue_ack_count']),(2,125,125))
        self.assertEqual(d['jobs'][0]['status'],'PENDING')
        self.assertEqual(self.db.execute("SELECT count(*) FROM grok_jobs WHERE status='ACK'").fetchone()[0],125)
    def test_late_result_still_accepted_no_replay(self):
        self.op(gd.ADMIN,{'target':'controller','action':'CHECK_CONNECTION'},1000)
        job=self.op(gd.BOT+'poll',{},1000)['jobs'][0]
        self.assertTrue(self.op(gd.BOT+'ack',{'id':job['id']},1000)['first'])
        self.assertEqual(self.op(gd.ADMIN,None,2000)['overdue_ack_count'],1)
        self.op(gd.ADMIN,{'target':'controller','action':'CHECK_CONNECTION'},2000)
        self.assertEqual(len(self.op(gd.BOT+'poll',{},2000)['jobs']),1)
        self.assertFalse(self.op(gd.BOT+'ack',{'id':job['id']},2000)['first'])
        self.op(gd.BOT+'result',{'id':job['id'],'status':'DONE','result':'verified'},2000)
        self.assertEqual(self.op(gd.ADMIN,None,2001)['overdue_ack_count'],0)
    def test_recent_ack_not_overdue(self):
        self.seed('ACK',1,ack=1500)
        self.assertEqual(self.op(gd.ADMIN,None)['overdue_ack_count'],0)

if __name__=='__main__':
    unittest.main()
