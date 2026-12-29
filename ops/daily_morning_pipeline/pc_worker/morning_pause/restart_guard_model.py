#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""restart_guard_model.py — 수집기 정지·재시작 안전장치의 모의 상태 기계 (PC를 건드리지 않음).

시각은 초(자정 기준).
- 05:45 CASE_BOUNDARY_STOP 을 둔다. 1호·14호는 수집기가 사건 경계에서 멈춘 뒤 TRIAL_OVERRIDE_STOP 을 둔다(교대가 정지 파일을 지우지 못하게).
- 08:00 해제: 리치빌2는 CASE_BOUNDARY_STOP 제거. 1호·14호는 TRIAL_OVERRIDE_STOP 제거 → 교대 스크립트가 자기 차례 규칙대로 CASE_BOUNDARY_STOP 을 관리.
- 08:10 안전장치(PC 안 예약 작업, 본체와 별개): 우리가 둔 정지 파일이 남아 있으면 지우고, 수집기가 없고 정지 플래그도 없으면 기존 시작 스크립트로 켠다.
  교대 PC는 차례가 아닐 때 켜지 않는다.
"""
H = lambda h, m: h * 3600 + m * 60


def simulate(pc, stop_cleared_at, supervisor_restarts, alternator=False, guard_failed=False):
    st = {"case_stop": False, "override": False, "collector": True}
    # 05:45
    st["case_stop"] = True
    st["collector"] = False  # 사건 경계에서 멈춤(모의)
    if alternator:
        st["override"] = True
    safety_acted = False
    if stop_cleared_at is not None and not guard_failed:
        if alternator:
            st["override"] = False
            # 08:00 은 1호 차례가 아님(1호 30~55분) → 교대가 CASE_BOUNDARY_STOP 유지
            st["case_stop"] = True
        else:
            st["case_stop"] = False
        if supervisor_restarts and not st["case_stop"]:
            st["collector"] = True
    # 08:10 독립 안전장치
    if alternator:
        if st["override"]:
            st["override"] = False
            safety_acted = True
        # 교대 규칙: 08:10 은 1호 차례 아님 → 정지 유지. 수집기를 억지로 켜지 않는다.
        st["case_stop"] = True
    else:
        if st["case_stop"]:
            st["case_stop"] = False
            safety_acted = True
        if not st["collector"] and not st["case_stop"]:
            st["collector"] = True
            safety_acted = True
    forced = alternator and st["collector"]
    running = st["collector"] if not alternator else (not st["override"])
    return {"pc": pc, "collector_running_at_0815": running, "safety_acted": safety_acted,
            "override_cleared": (not st["override"]) if alternator else None,
            "forced_against_alternation": forced, "case_stop_left": st["case_stop"]}
