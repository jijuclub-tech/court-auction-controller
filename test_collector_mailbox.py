import sqlite3
import unittest
import collector_mailbox as m

class MailboxTest(unittest.TestCase):
 def setUp(self):
  self.con=sqlite3.connect(":memory:");self.con.row_factory=sqlite3.Row
  self.con.execute("CREATE TABLE collectors(name,type,status,token_hash)")
  self.con.executemany("INSERT INTO collectors VALUES(?,?,?,?)",[
   ("collector-01","control","approved","x"),("collector-02","control","approved","y"),
   ("collector-03","control","blocked","z"),("collector-04","supply","approved","q")])
  self.con.commit();m.init(self.con)
 def pub(self,target="ALL",action="REPORT_NOW",payload=None):
  return m.publish(self.con,dict(target=target,action=action,payload=payload or {},request_id="request-001"),1)
 def test_broadcast_and_redelivery(self):
  p=self.pub();self.assertEqual(len(p["recipients"]),2)
  a=m.poll(self.con,"collector-01",{})
  self.assertEqual(a,m.poll(self.con,"collector-01",{}))
  self.assertEqual(len(m.poll(self.con,"collector-02",{})),1)
  self.assertEqual(m.poll(self.con,"collector-03",{}),[])
  self.assertEqual(self.pub()["id"],p["id"])
 def test_target_and_ack(self):
  i=self.pub("collector-01")["id"]
  with self.assertRaises(PermissionError):m.ack(self.con,"collector-02",dict(id=i,status="RECEIVED"))
  for phase in ("RECEIVED","RUNNING","DONE"):
   b=dict(id=i,status=phase);m.ack(self.con,"collector-01",b);m.ack(self.con,"collector-01",b)
  self.assertEqual(m.poll(self.con,"collector-01",{}),[])
  with self.assertRaises(ValueError):m.ack(self.con,"collector-01",dict(id=i,status="FAILED"))
 def test_reject_unknown_and_conflict(self):
  with self.assertRaises(ValueError):self.pub(action="SHELL")
  with self.assertRaises(ValueError):self.pub("collector-03")
  self.pub()
  with self.assertRaises(ValueError):self.pub("collector-02")
 def test_no_direct_completion(self):
  i=self.pub()["id"]
  with self.assertRaises(ValueError):m.ack(self.con,"collector-01",dict(id=i,status="DONE"))
 def test_guidance_and_approval(self):
  with self.assertRaises(ValueError):self.pub(action="ERROR_GUIDANCE",payload={"error_code":"bad code","message":"x"})
  self.assertEqual(len(self.pub(action="ERROR_GUIDANCE",payload={"error_code":"HTTP_429","message":"Wait for permitted retry"})["recipients"]),2)

if __name__=="__main__":unittest.main()
