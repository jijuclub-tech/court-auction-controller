# operating_principles — 법원경매 정보 수집 운영백서

- **기준 문서: `OPERATING_PRINCIPLES.md`** (이름은 「법원경매 정보 수집 운영백서」). 이 파일 하나로 통일하며 WHITEPAPER.md는 두지 않는다.
- 백서는 계속 개정한다. 개정하면 「10. 개정 이력」에 판·날짜·바뀐 점을 적고, 이전 판은 `history/`에 보관한다.
- `schedule/build_schedule.py --date YYYY-MM-DD`: 경매 일정표 생성(저장된 원자료만 사용, 법원 요청 없음).
- `schedule/schedule_<날짜>.json|md`, `schedule/schedule_today.json`: 일정표. 봇은 `schedule_today.json`을 읽고 일정표에 없는 일은 하지 않는다.
- `daily_report/TEMPLATE.md`: 매일 22:00 KST 수행률 보고 양식. 보고서는 `daily_report/<날짜>.md`.
- 관리: 수2호.
