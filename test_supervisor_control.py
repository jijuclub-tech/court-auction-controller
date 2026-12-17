import sqlite3, unittest
import collector_mailbox as m

class Control(unittest.TestCase):
 def setUp(self):
    self.db=sqlite3.connect(":memory:")
    self.db.row_factory=sqlite3.Row
    self.db.execute("CREATE TABLE collectors(name,type,status,token_hash)")
    self.db.executemany("INSERT INTO collectors VALUES(?,?,?,?)",[(n,"control","approved","fixture") for n in ["collector-03","collector-04"]])
    self.db.commit()
    m.init(self.db)
 def pub(self,op="INSTALL",version="0.1.1",target="collector-03",id="request-01"):
    return m.publish(self.db,dict(target=target,request_id=id,action="SUPERVISOR_"+op,payload={"version":version} if version else {}))
 def test_target(self):
    for name in ("ALL","EXTERNAL","collector-04"):
        with self.assertRaises(ValueError):self.pub(target=name)
 def test_package(self):
    for v in ("../../attack","0.1.9","https://example.com",""):
        with self.assertRaises(ValueError):self.pub(version=v)
    with self.assertRaises(ValueError):self.pub("RESTART")
 def test_operations(self):
    for i,(op,v) in enumerate([("INSTALL","0.1.0"),("UPGRADE","0.1.1"),("RESTART",None),("ROLLBACK",None)]):
        mid=self.pub(op,v,id="request-0"+str(i))["id"]
        self.assertEqual(self.pub(op,v,id="request-0"+str(i))["id"],mid)
        with self.assertRaises(ValueError):self.pub(id="conflict-001")
        self.assertEqual(m.poll(self.db,"collector-04",{}),[])
        self.assertEqual(m.poll(self.db,"collector-03",{})[0]["id"],mid)
        for phase in ("RECEIVED","RUNNING","DONE"):
            m.ack(self.db,"collector-03",dict(id=mid,status=phase))
 def test_bound_download(self):
    mid=self.pub()["id"]
    class Handler:
        name="collector-03"
        def db_module(h):return self.db
        def _collector_ok(h,db,name):return {"type":"control"}
        def _body(h):return dict(name=h.name,id=mid)
        def _json(h,code,data):h.code,h.data=code,data
    h=Handler()
    def call():
        m.route(h,"POST","/api/collector/mailbox/release",{})
        return h.code
    self.assertEqual(call(),403)
    for status in ("RECEIVED","RUNNING"):
        m.ack(self.db,h.name,dict(id=mid,status=status))
    self.assertEqual(call(),200)
    self.assertEqual(h.data["bundle"],m.release("0.1.1"))
    h.name="collector-04"
    self.assertEqual(call(),403)
 def test_reports(self):
    self.assertTrue(m.first_report(self.db,"collector-03","f"*64))
    self.assertFalse(m.first_report(self.db,"collector-03","f"*64))
    self.assertTrue(m.first_report(self.db,"collector-04","f"*64))

class ControlRoute(unittest.TestCase):
 def test_route_and_receipt(self):
    import controller as h, tempfile
    from pathlib import Path
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        with patch.multiple(h,DATA=d,SHOTS=d/'shots',UPDATES=d/'updates',DB_PATH=d/'controller.db'), patch.object(h,'notify') as notify:
            h.init()
            with h.db() as db:
                db.execute("INSERT INTO collectors(name,status,type,token_hash) VALUES('collector-03','approved','control',?)",(h.th('fixture'),))
                db.commit()
            r=h.Handler.__new__(h.Handler)
            r.headers={'X-Collector-Token':'fixture'}
            r._admin=lambda:True
            def req(route,**body):
                r.path='/api/'+route
                r._body=lambda:dict(name='collector-03',**body)
                reply=[]
                r._json=lambda code,obj:reply.append((code,obj))
                r._route("POST")
                self.assertEqual(reply[0][0],200,reply)
                return reply[0][1]
            mid=req("admin/mailbox",target="collector-03",request_id="qa-mailbox-01",action="SUPERVISOR_INSTALL",payload={"version":"0.1.1"})["id"]
            self.assertEqual(req("collector/mailbox/poll")["messages"][0]["id"],mid)
            for phase in ["RECEIVED","RUNNING"]:
                req("collector/mailbox/ack",id=mid,status=phase)
            self.assertEqual(req("collector/mailbox/release",id=mid)["bundle"]["version"],"0.1.1")
            req("collector/mailbox/ack",id=mid,status="DONE",result={"code":"SUPERVISOR_READY"})
            for _ in range(2):
                resp=req("collector/report",event_id='a'*64,task_type='supervisor',case_no='fixture',needs_human=True,error='STEP_LOOP')
            self.assertTrue(resp["duplicate"])
            notify.assert_called_once()
            with h.db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM reports").fetchone()[0],1)
