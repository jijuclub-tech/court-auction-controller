#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pc_worker/tests_offline_3ip.py — 3 IP 새벽 배정 모의 시험. 법원에 접속하지 않는다."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = os.path.join(HERE, "plans", "2026-12-30", "assign_3ip_morning.json")
DATE = "2026-12-30"
H = lambda h, m: h * 3600 + m * 60
results = []


def check(name, cond, detail=""):
    results.append({"test": name, "ok": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + (" | " + detail if detail else ""))


def run_shard(root, shard, scen, after08=False):
    sp = os.path.join(root, "scen_%s.json" % shard)
    json.dump(scen, open(sp, "w"))
    wd = os.path.join(root, shard)
    cmd = [sys.executable, os.path.join(HERE, "run_shard.py"), "--plan", PLAN, "--shard", shard, "--date", DATE,
           "--work-dir", wd, "--simulate", sp]
    if after08:
        cmd.append("--after08")
    cp = subprocess.run(cmd, capture_output=True, text=True)
    log = json.load(open(os.path.join(wd, "shard_run_%s_%s.json" % (DATE, shard))))
    return cp.returncode, log


def merge(root, write=False, pipe=None):
    cmd = [sys.executable, os.path.join(HERE, "merge_shards.py"), "--date", DATE, "--plan", PLAN, "--results-dir", root]
    if write:
        cmd += ["--write", "--pipe-root", pipe]
    cp = subprocess.run(cmd, capture_output=True, text=True)
    return json.loads(cp.stdout)


def main():
    plan = json.load(open(PLAN, encoding="utf-8"))
    sys.path.insert(0, HERE)
    import assign_3ip_morning as A
    v = A.verify(plan)
    check("배정 중복·누락 0", v["ok"] and v["duplicates"] == 0 and v["missing"] == 0, json.dumps(v, ensure_ascii=False))
    ips = {x["public_ip"] for x in plan["assignments"]}
    check("배정 IP는 HO1·RICH1 뿐(박스 5차 0)", ips <= {"121.152.189.253", "116.41.118.161"}, str(ips))
    check("법원 조회 1·2·4차는 박스", all(c["shard_id"] == "BOX" for c in plan["court_lookups"]))

    base = {"start_sec": H(6, 0), "deadline": H(7, 45), "sec_per_req": 10.0}

    # 1 정상 완료
    r = tempfile.mkdtemp()
    out = {}
    for sh in ("HO1", "RICH1"):
        out[sh] = run_shard(r, sh, dict(base))
    m = merge(r)
    ends = {sh: out[sh][1]["courts"] for sh in out}
    check("정상 완료: 315건 모두 확인", m["checked_cases"] == 315 and m["unchecked_cases"] == 0, json.dumps(m["per_ip"], ensure_ascii=False))
    check("정상 완료: 법원 사이 대기 120~180초", all(120 <= c.get("gap_before_next_sec", 150) <= 180 for sh in ends for c in ends[sh]),
          json.dumps({sh: [c.get("gap_before_next_sec") for c in ends[sh]] for sh in ends}))
    shutil.rmtree(r)

    # 2 한 IP 차단 (HO1 06:40 차단)
    r = tempfile.mkdtemp()
    rc1, l1 = run_shard(r, "HO1", dict(base, block_at=H(6, 40), shard="HO1"))
    rc2, l2 = run_shard(r, "RICH1", dict(base))
    m = merge(r)
    check("한 IP 차단: 차단 IP 종료코드 3, 멈춤", rc1 == 3 and "차단" in (l1.get("stopped") or ""), l1.get("stopped"))
    check("한 IP 차단: 다른 IP는 자기 몫만, 차단 IP 몫을 가져가지 않음", m["per_ip"]["RICH1"]["unchecked"] == 0 and m["per_ip"]["HO1"]["unchecked"] > 0 and not m["foreign_ignored"],
          json.dumps(m["per_ip"], ensure_ascii=False))
    # 08시 뒤 같은 IP가 이어받음
    rc3, l3 = run_shard(r, "HO1", dict(base, start_sec=H(8, 5), deadline=H(23, 0)), after08=True)
    m2 = merge(r)
    check("차단 뒤 08시 이후 같은 IP 이어받기 → 315", m2["checked_cases"] == 315, json.dumps(m2["per_ip"], ensure_ascii=False))
    shutil.rmtree(r)

    # 3 PC 연결 끊김 (RICH1 06:30)
    r = tempfile.mkdtemp()
    run_shard(r, "HO1", dict(base))
    rc, l = run_shard(r, "RICH1", dict(base, disconnect_at=H(6, 30), shard="RICH1"))
    m = merge(r)
    part = m["per_ip"]["RICH1"]["checked"]
    check("PC 연결 끊김: 끊긴 곳의 저장분까지 병합, 다른 IP 영향 없음", rc == 5 and 0 < part < 148 and m["per_ip"]["HO1"]["checked"] == 167,
          json.dumps(m["per_ip"], ensure_ascii=False))
    rc, l = run_shard(r, "RICH1", dict(base, start_sec=H(6, 50)))
    m = merge(r)
    check("PC 재연결 뒤 같은 IP 이어받기(처리한 사건 건너뜀)", m["checked_cases"] == 315, json.dumps(m["per_ip"], ensure_ascii=False))
    shutil.rmtree(r)

    # 4 08시(07:45) 초과: 속도를 절반으로 늦춤
    r = tempfile.mkdtemp()
    for sh in ("HO1", "RICH1"):
        run_shard(r, sh, dict(base, sec_per_req=20.0))
    m = merge(r)
    check("느려서 07:45 초과: 일부만 확인, 미확인은 해당 IP에 남음", 0 < m["checked_cases"] < 315 and m["unchecked_cases"] == 315 - m["checked_cases"],
          json.dumps(m["per_ip"], ensure_ascii=False))
    for sh in ("HO1", "RICH1"):
        run_shard(r, sh, dict(base, start_sec=H(8, 5), sec_per_req=20.0), after08=True)
    m = merge(r)
    check("08시 이후 이어받기로 나머지 완료", m["checked_cases"] == 315, json.dumps(m["per_ip"], ensure_ascii=False))
    shutil.rmtree(r)

    # 5 결과 병합: 중복·다른 IP 몫 무시, 기존 파일 백업
    r = tempfile.mkdtemp()
    for sh in ("HO1", "RICH1"):
        run_shard(r, sh, dict(base))
    shutil.copytree(os.path.join(r, "HO1"), os.path.join(r, "HO1_copy"))
    # RICH1 이 HO1 몫 파일을 잘못 가진 경우
    bad = os.path.join(r, "bad")
    os.makedirs(bad)
    src = [f for f in os.listdir(os.path.join(r, "HO1")) if f.startswith("docs_delta_")][0]
    d = json.load(open(os.path.join(r, "HO1", src)))
    d["shard"] = "RICH1"
    json.dump(d, open(os.path.join(bad, src.replace(".json", "_x.json")), "w"))
    pipe = tempfile.mkdtemp()
    os.makedirs(os.path.join(pipe, "docs_delta"))
    json.dump({"old": True}, open(os.path.join(pipe, "docs_delta", "docs_delta_%s.json" % DATE), "w"))
    m = merge(r, write=True, pipe=pipe)
    hist = os.listdir(os.path.join(pipe, "history", "docs_delta"))
    check("결과 병합: 중복 결과는 한 번만, 다른 IP 몫 결과는 무시", m["checked_cases"] == 315 and len(m["duplicates_ignored"]) > 0 and len(m["foreign_ignored"]) > 0,
          "dups=%d foreign=%d" % (len(m["duplicates_ignored"]), len(m["foreign_ignored"])))
    check("결과 병합: 기존 docs_delta 파일은 history 로 복사 보존", len(hist) == 1 and json.load(open(os.path.join(pipe, "history", "docs_delta", hist[0]))).get("old") is True)
    shutil.rmtree(r)
    shutil.rmtree(pipe)

    # 6 재시작 안전장치 모의 (파일 상태 기계)
    sys.path.insert(0, os.path.join(HERE, "morning_pause"))
    import restart_guard_model as G
    s = G.simulate("rich2", stop_cleared_at=H(8, 0), supervisor_restarts=True)
    check("재시작: 리치빌2 정지 해제 뒤 감독기 재시작", s["collector_running_at_0815"], json.dumps(s, ensure_ascii=False))
    s = G.simulate("rich2", stop_cleared_at=None, supervisor_restarts=False)
    check("재시작: 정지 파일이 안 지워져도 08:10 안전장치가 해제·재시작", s["collector_running_at_0815"] and s["safety_acted"], json.dumps(s, ensure_ascii=False))
    s = G.simulate("1ho", stop_cleared_at=H(8, 0), supervisor_restarts=False, alternator=True)
    check("재시작: 1호 교대 정지(TRIAL_OVERRIDE_STOP) 08:10 해제, 차례 아니면 교대 규칙 따름", s["override_cleared"] and not s["forced_against_alternation"], json.dumps(s, ensure_ascii=False))
    s = G.simulate("1ho", stop_cleared_at=None, supervisor_restarts=True, alternator=True, guard_failed=True)
    check("재시작: 1호 안전장치 자체가 실패해도 08:10 작업이 따로 해제", s["override_cleared"], json.dumps(s, ensure_ascii=False))

    ok = all(x["ok"] for x in results)
    out = os.path.join(HERE, "tests_offline_3ip_result.json")
    json.dump({"ok": ok, "results": results}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("ALL OK" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
