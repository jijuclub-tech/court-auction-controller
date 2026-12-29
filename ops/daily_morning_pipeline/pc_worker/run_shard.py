#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pc_worker/run_shard.py — 배정 파일(assign_3ip_morning.json)에서 자기 IP(shard) 몫만 법원별로 차례대로 조회한다.

- 법원마다 docs_delta_worker.py 를 --shard <IP> --court-code <법원> 으로 한 번씩 부른다(작업자는 법원 1곳만 처리).
- 법원과 법원 사이는 120~180초 쉰다(한영님 12/29 11:55).
- 차단(종료코드 3)이면 그 IP는 멈추고 30분 쉰다. 남은 사건은 다른 IP로 넘기지 않는다.
- 시작 거부(종료코드 2)이면 다음 법원으로 넘어가지 않고 멈춘다.
- --deadline 이후 새 법원 시작 안 함. 07:45~08:00 은 작업자가 스스로 요청하지 않는다.
- --simulate 는 법원에 접속하지 않고 모의 결과만 만든다(시험용).
"""
import argparse
import datetime
import json
import os
import random
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KST = datetime.timezone(datetime.timedelta(hours=9))


def now():
    return datetime.datetime.now(KST)


def hm_today(s):
    h, m = [int(x) for x in s.split(":")]
    return now().replace(hour=h, minute=m, second=0, microsecond=0)


def write_json(p, o):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def simulate_court(wd, date, shard, a, scenario, clock, after08=False):
    """모의: 사건마다 결과를 만들고 progress/result/status 를 작업자와 같은 이름으로 쓴다."""
    cc = a["court_code"]
    tag = "%s_%s_%s" % (date, cc, shard)
    prog_p = os.path.join(wd, "progress_%s.json" % tag)
    prog = {}
    if os.path.exists(prog_p):
        prog = json.load(open(prog_p, encoding="utf-8"))
    done = set(prog.get("checked_case_keys") or [])
    status, rc, reason = "DONE", 0, None
    t = clock[0]
    for c in a["cases"]:
        k = cc + "|" + c["sa_no"]
        if k in done:
            continue
        if scenario.get("disconnect_at") and t >= scenario["disconnect_at"] and shard == scenario.get("shard"):
            status, rc, reason = "DISCONNECTED", 5, "PC 연결 끊김(모의)"
            break
        if scenario.get("block_at") and t >= scenario["block_at"] and shard == scenario.get("shard"):
            status, rc, reason = "BLOCKED", 3, "차단(모의)"
            break
        if not after08 and t >= scenario.get("deadline", 7 * 3600 + 45 * 60):
            status, rc, reason = "PARTIAL", 0, "deadline"
            break
        t += 2 * scenario.get("sec_per_req", 10.0)
        done.add(k)
    clock[0] = t
    deltas = [{"case_key": k, "court_code": cc, "change_kind": "INITIAL_SNAPSHOT"} for k in sorted(done)]
    write_json(prog_p, {"date": date, "court_code": cc, "checked_case_keys": sorted(done), "failed": {}})
    write_json(os.path.join(wd, "docs_delta_%s.json" % tag),
               {"date": date, "court_code": cc, "shard": shard, "public_ip": None, "deltas": deltas})
    rem = len(a["cases"]) - len([c for c in a["cases"] if cc + "|" + c["sa_no"] in done])
    if rem and status == "DONE":
        status = "PARTIAL"
    summ = {"date": date, "court_code": cc, "shard": shard, "status": status, "stop_reason": reason,
            "assigned_cases": len(a["cases"]), "checked_total": len(a["cases"]) - rem, "remaining": rem,
            "simulated": True, "sim_clock_sec": t}
    write_json(os.path.join(wd, "status_%s.json" % tag), summ)
    return rc, summ


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--shard", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--deadline", default="07:45")
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--dry-run", action="store_true", help="작업자 --dry-run (시작 전 확인만, 법원 요청 없음)")
    ap.add_argument("--simulate", default=None, help="모의 시나리오 JSON (법원 접속 없음)")
    ap.add_argument("--after08", action="store_true", help="08시 이후 이어받기(작업자 deadline 없음, 07:45 제한 없음)")
    a = ap.parse_args()

    plan = json.load(open(a.plan, encoding="utf-8"))
    mine = [x for x in plan["assignments"] if x["shard_id"] == a.shard]
    os.makedirs(a.work_dir, exist_ok=True)
    run_log = {"shard": a.shard, "date": a.date, "started_at": now().strftime("%F %T KST"), "courts": []}
    scenario = json.load(open(a.simulate, encoding="utf-8")) if a.simulate else None
    clock = [scenario.get("start_sec", 6 * 3600)] if scenario else None
    rc_final = 0
    deadline = None if a.after08 else hm_today(a.deadline)
    for i, x in enumerate(mine):
        if i > 0:
            gap = random.uniform(120, 180)
            run_log["courts"][-1]["gap_before_next_sec"] = round(gap, 1)
            if scenario:
                clock[0] += gap
            else:
                time.sleep(gap)
        if not scenario and deadline and now().strftime("%Y-%m-%d") == a.date and now() >= deadline:
            run_log["stopped"] = "deadline %s 이후 새 법원 시작 안 함" % a.deadline
            break
        if scenario and not a.after08 and clock[0] >= scenario.get("deadline", 7 * 3600 + 45 * 60):
            run_log["stopped"] = "deadline"
            break
        if scenario:
            rc, summ = simulate_court(a.work_dir, a.date, a.shard, x, scenario, clock, a.after08)
        else:
            cmd = [a.python, os.path.join(HERE, "docs_delta_worker.py"), "--cases", os.path.abspath(a.plan),
                   "--shard", a.shard, "--court-code", x["court_code"], "--date", a.date,
                   "--work-dir", os.path.abspath(a.work_dir)]
            if a.baseline:
                cmd += ["--baseline", a.baseline]
            if not a.after08:
                cmd += ["--deadline", a.deadline]
            if a.dry_run:
                cmd += ["--dry-run"]
            cp = subprocess.run(cmd, capture_output=True, text=True)
            rc = cp.returncode
            try:
                summ = json.loads(cp.stdout)
            except Exception:
                summ = {"status": "ERROR", "stdout": cp.stdout[-500:], "stderr": cp.stderr[-500:]}
        run_log["courts"].append({"court_code": x["court_code"], "court": x["court"], "assigned": x["assigned_cases"],
                                  "rc": rc, "status": summ.get("status"), "stop_reason": summ.get("stop_reason"),
                                  "checked_total": summ.get("checked_total"), "remaining": summ.get("remaining")})
        if rc == 3 or summ.get("status") in ("BLOCKED",):
            run_log["stopped"] = "차단: 이 IP는 30분 쉬고, 남은 사건은 08시 뒤 같은 IP가 이어받음(다른 IP로 옮기지 않음)"
            rc_final = 3
            break
        if rc == 2:
            run_log["stopped"] = "시작 거부: 다음 법원으로 넘어가지 않음"
            rc_final = 2
            break
        if summ.get("status") == "DISCONNECTED":
            run_log["stopped"] = "PC 연결 끊김: 결과는 마지막으로 저장된 사건까지"
            rc_final = 5
            break
        if rc not in (0,):
            rc_final = rc
    run_log["ended_at"] = now().strftime("%F %T KST")
    run_log["rc"] = rc_final
    write_json(os.path.join(a.work_dir, "shard_run_%s_%s.json" % (a.date, a.shard)), run_log)
    print(json.dumps(run_log, ensure_ascii=False, indent=1))
    return rc_final


if __name__ == "__main__":
    sys.exit(main())
