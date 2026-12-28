"""Exercise real HTTP handlers against a disposable controller database."""
import concurrent.futures
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_controller

SLOTS = "/api/collector/pico/slots"
BIND = "/api/collector/pico/bind"
RESERVE = "/api/admin/pico/reserve"
CLAIM = "/api/collector/key/claim"
CONNECT = "/api/collector/connect"
UID = "1234ABCDEF567890"


class PicoTests(unittest.TestCase):
    call = test_controller.ControllerTests.call
    admin = test_controller.ControllerTests.admin
    register = test_controller.ControllerTests.register

    @classmethod
    def setUpClass(cls):
        cls.env = patch.dict(os.environ, CONTROLLER_TRUSTED_HTTPS_PROXY="0")
        cls.env.start()
        test_controller.ControllerTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        test_controller.ControllerTests.tearDownClass.__func__(cls)
        cls.env.stop()

    def bind(self, n, uid, token, **extra):
        return self.call(BIND, dict(number=n, uid=uid, **extra), {"X-Collector-Token": token})

    def test_private_list_and_legacy_setup(self):
        name = "CoLLector_001"
        self.register(name)
        status, page = self.call(SLOTS, {"uid": UID})
        self.assertEqual(status, 200)
        self.assertEqual([s["number"] for s in page["slots"]], list(range(1, 101)))
        self.assertNotIn(name, json.dumps(page))
        self.assertNotIn(UID, json.dumps(page))
        first = page["slots"][0]
        self.assertEqual(first["state"], "ready")
        key = self.test_tokens[name]
        self.assertEqual(self.call(CONNECT, {"name": first["name"]}, {"X-Collector-Token":key})[0], 200)
        status, result = self.bind(1, UID, key, name=first["name"])
        self.assertEqual((status,result["name"],result["uid"]), (200, first["name"], UID))
        self.assertTrue(self.bind(1, UID.lower(), key)[1]["existing"])
        self.c.init()
        info = self.call(SLOTS, {"uid": UID})[1]
        self.assertEqual((info["current"], info["slots"][0]["state"]), (1,"mine"))
        self.assertEqual(self.bind(1, "FF12ABCD56789001", key)[0],409)
        self.register("collector-02")
        self.assertEqual(self.bind(2, UID, self.test_tokens["collector-02"])[0],409)
        self.assertNotIn(UID, json.dumps(self.admin("/api/admin/state")[1]))

    def test_reservation_requires_admin_and_does_not_approve(self):
        b = {"number":100}
        self.assertEqual(self.call(RESERVE,b)[0],403)
        self.assertEqual(self.admin(RESERVE,b)[0],200)
        self.assertEqual(self.admin(RESERVE,b)[0],409)
        s = self.admin("/api/admin/state")[1]["pico_slots"][-1]
        self.assertEqual((s["state"],s["accounts"]),("blocked",["collector-100"]))
        self.assertEqual(self.bind(100,UID,"wrong")[0],403)

    def test_malformed_inputs(self):
        for n in [0,101,True,"1",None,1.2]:
            self.assertEqual(self.bind(n,UID,"x")[0],400)
        for uid in ["0"*16, None, 1, "AB", "Z"*16, "Aa"*8]:
            self.assertEqual(self.call(SLOTS, {"uid":uid})[0],400)

    def test_wrong_key_blocked_and_ambiguous(self):
        name = "collector-04"
        self.register(name)
        key = self.test_tokens[name]
        self.assertEqual(self.bind(4, UID, "wrong")[0],403)
        self.assertEqual(self.bind(4, UID, key, name="#005")[0],403)
        self.admin("/api/admin/collector", {"name":name,"status":"blocked"})
        self.assertEqual(self.bind(4, UID, key)[0],403)
        self.register(name)
        self.register("collector_4")
        self.assertEqual(self.bind(4, UID, key)[0],403)

    def test_race_and_restart(self):
        self.register("collector-05")
        token = self.test_tokens["collector-05"]
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda i:self.bind(5,"ABCDEF012345678"+str(i),token)[0], [0,1]))
        self.assertEqual(sorted(results),[200,409])
        self.c.init()
        with self.c.db() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM pico_links WHERE number=5").fetchone()[0],1)

    def test_forwarded_transport(self):
        body = {"uid":UID}
        proxy = {"X-Forwarded-For":"192.0.2.10","X-Forwarded-Proto":"https"}
        self.assertEqual(self.call(SLOTS,body,proxy)[0],403)
        with patch.dict(os.environ, CONTROLLER_TRUSTED_HTTPS_PROXY="1"):
            self.assertEqual(self.call(SLOTS,body,proxy)[0],200)
            proxy["X-Forwarded-Proto"]="http"
            self.assertEqual(self.call(SLOTS,body,proxy)[0],403)

    def test_real_wallet_code_once(self):
        import key_wallet
        import collector_key_wallet_T_v0_2 as wallet
        name = "COL-NODE-06"
        dest = Path(self.tmp.name)
        password = "EXAMPLE-password-123456"
        vault, master = key_wallet.new_wallet(password)
        key_wallet.write_private(dest/"wallet.json",vault,create=True)
        key_wallet.erase(master)
        wallet.provision_batch(dest/"wallet.json",self.c.DB_PATH,[(name,"control")],dest/"out",password)
        package = json.loads((dest/"out"/(name+".pair.json")).read_text())
        b = {"name":"#006","claim_code":package["claim_code"]}
        code, response = self.call(CLAIM,b)
        self.assertEqual((code,response["name"]),(200,"#006"))
        self.assertEqual(self.call(CLAIM,b)[0],403)
        self.assertEqual(self.bind(6,"ABCDEF0123456789",response["collector_token"])[0],200)

    def test_legacy_database_retained(self):
        name = "collector-07"
        self.register(name)
        with self.c.db() as con:
            con.execute("INSERT INTO pico_links(number,uid,name) VALUES(7,?,?)",("0123456789abcdef",name))
        self.c.init()
        self.assertTrue(self.bind(7,"0123456789ABCDEF",self.test_tokens[name])[1]["existing"])

    def test_number_only_connect_and_conflict(self):
        self.register("collector-09")
        key = self.test_tokens["collector-09"]
        headers = {"X-Collector-Token":key}
        self.assertEqual(self.call(CONNECT,{"number":9},headers)[0],200)
        self.assertEqual(self.call(CONNECT,{"number":9,"name":"#010"},headers)[0],403)
        self.assertEqual(self.call(CONNECT,{"number":9},{"X-Collector-Token":"bad"})[0],403)

    def test_simultaneous_reservation(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda _: self.admin(RESERVE,{"number":60})[0], [0,1]))
        self.assertEqual(sorted(codes),[200,409])
