import json
import os
import secrets
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import controller as c
import grok_receiver as client


class Direct(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.key = secrets.token_hex(32)
        context = patch.multiple(c, DATA=root, DB_PATH=root/'controller.db',
                                 SHOTS=root/'shots', UPDATES=root/'updates', ADMIN_TOKEN=self.key)
        context.start()
        self.addCleanup(context.stop)
        c.init()
        c.init()
        srv = c.ThreadingHTTPServer(('127.0.0.1',0),c.Handler)
        self.addCleanup(srv.server_close)
        self.origin = 'http://127.0.0.1:'+str(srv.server_port)
        env = patch.dict(os.environ, GROK_CONTROLLER=self.origin, GROK_DIRECT_TOKEN=secrets.token_hex(32),
                         CF_ACCESS_CLIENT_ID='')
        env.start()
        self.addCleanup(env.stop)
        threading.Thread(target=srv.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(srv.shutdown)

    def admin(self, data=None, key=None):
        req = urllib.request.Request(self.origin+'/api/admin/grok',
            None if data is None else json.dumps(data).encode(),{'X-Admin-Token':key or self.key})
        with urllib.request.urlopen(req,timeout=3) as response:
            return json.load(response)

    def test_cycle(self):
        self.assertFalse(self.admin()['online'])
        for _ in range(2):
            self.admin(dict(target='fleet',action='CHECK_UPGRADE'))
        job, = client.call('poll')['jobs']
        self.assertEqual(job['status'],'PENDING')
        self.assertTrue(self.admin()['online'])
        key=job['id']
        with self.assertRaises(urllib.error.HTTPError):
            client.call('result',id=key,status='DONE',result='early')
        self.assertTrue(client.call('ack',id=key)['first'])
        self.assertFalse(client.call('ack',id=key)['first'])
        for _ in range(2):
            client.call('result',id=key,status='BLOCKED',result='승인 필요')
        with self.assertRaises(urllib.error.HTTPError):
            client.call('result',id=key,status='DONE',result='overwrite')
        self.assertEqual(self.admin()['jobs'][0]['status'],'BLOCKED')
        self.assertFalse(client.call('poll')['jobs'])

    def test_upgrade_failure(self):
        with c.db() as con:
            for i,action in enumerate(['NOTICE','SUPERVISOR_INSTALL','SUPERVISOR_UPGRADE']):
                con.execute("INSERT INTO mailbox_messages VALUES(?,?,?,?,'{}',?)",
                            (str(i),str(i),'collector-03',action,int(time.time())))
                con.execute("INSERT INTO mailbox_deliveries(id,name,status,at) VALUES(?,'collector-03','RUNNING',?)",
                            (str(i),int(time.time())))
                con.commit()
                c.collector_mailbox.ack(con,'collector-03',dict(id=str(i),status='FAILED'))
                self.assertEqual(len(client.call('poll')['jobs']),min(i,1))
        self.assertEqual(client.call('poll')['jobs'][0]['target'],'collector-03')

    def test_auth(self):
        with self.assertRaises(urllib.error.HTTPError) as exc:
            self.admin(key=os.environ['GROK_DIRECT_TOKEN'])
        self.assertEqual(exc.exception.code,403)
        with self.assertRaises(urllib.error.HTTPError):
            self.admin(dict(target='controller',action='EXEC'))
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(urllib.request.Request(self.origin+'/api/bot/direct/poll',b'{}',
                                   {'X-Grok-Token':self.key}))
        with patch.dict(os.environ,GROK_CONTROLLER='http://example.org'):
            with self.assertRaises(ValueError):
                client.call('poll')

    def test_expire(self):
        self.admin(dict(target='controller',action='CHECK_CONNECTION'))
        with c.db() as con:
            con.execute('UPDATE grok_jobs SET created=1')
        self.assertFalse(client.call('poll')['jobs'])
        self.assertEqual(self.admin()['jobs'][0]['status'],'EXPIRED')

    def test_bot_restart(self):
        self.admin(dict(target='controller',action='CHECK_UPGRADE'))
        count=[]
        def check(job_id,action,target):
            count.append(job_id)
            return 'DONE','version checked'
        client.process_once(check)
        self.admin(dict(target='fleet',action='CHECK_STALL'))
        job,=client.call('poll')['jobs']
        client.call('ack',id=job['id'])
        client.process_once(check)
        self.assertEqual(len(count),1)
        self.assertEqual(client.call('poll')['jobs'][0]['status'],'ACK')
