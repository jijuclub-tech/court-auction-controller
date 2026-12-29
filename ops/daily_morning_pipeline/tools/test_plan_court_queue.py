import json, unittest
import plan_court_queue as q
CFG = json.loads((q.PIPE / "pipeline_config.json").read_text())
def sec(s):
    h, m = s.split(":"); return int(h) * 3600 + int(m) * 60
class T(unittest.TestCase):
    def test_real_dates(self):
        rows = q.rows_by_date()
        for d in ("2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05", "2027-01-06"):
            _, items = q.load(d); r = q.build(d, items, CFG, rows=rows); b = r["before_08"]
            nat = [x for x in r["s1_nationwide_by_date"] if "start" in x]
            self.assertEqual(nat[0]["sale_date"], d)
            self.assertEqual(nat, r["s1_nationwide_by_date"][:len(nat)])
            allv = sorted([("1" + x["sale_date"], x) for x in nat] + [(x["stage"], x) for x in b], key=lambda z: sec(z[1]["start"]))
            for (s, x), (u, y) in zip(allv, allv[1:]):
                self.assertGreaterEqual(sec(y["start"]) - sec(x["end"]), 120 if s == u else 540)
            self.assertLessEqual(sec(allv[-1][1]["end"]), sec("07:40"))
            self.assertTrue(all(x["stage"] in "245" for x in b + r["after_08"]))
            self.assertEqual(len([x for x in b + r["after_08"] if x["stage"] == "2"]), len({i["court_code"] for i in items if i["sale_date_iso"] == r["previous_sale_date"]}))
            self.assertTrue(all(x["est_pages"] % 2 == 0 for x in b if x["stage"] == "5"))
            self.assertLessEqual(sum(x["est_pages"] for x in nat), CFG["budget"]["1"])
            for s in "245":
                self.assertLessEqual(sum(x["est_pages"] for x in b if x["stage"] == s), CFG["budget"][s])
if __name__ == "__main__": unittest.main()
