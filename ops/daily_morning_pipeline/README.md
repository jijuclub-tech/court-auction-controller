# 아침 파이프라인

법원봇 배당 기준과 결과 경로는 [COURT_BOT_ASSIGNMENT.md](COURT_BOT_ASSIGNMENT.md)에 있다.

- `active_court_bots.json`: 활성 법원봇. 처음에는 01 서울중앙(B000210)만 활성.
- `pipeline_config.json`: 단계별 법원 요청량과 매체 조회 상한.
- `schema.json`: 법원별 변경분, 작업 목록, 법원봇 결과 규격.
- `tools/build_morning_tasks.py`: 저장된 자료로 활성 법원봇의 작업 목록 생성. `--write`가 없으면 저장하지 않는다.
- `tools/test_build_morning_tasks.py`: 로컬 테스트.
- 법원봇 결과: `court_bots/<YYYY-MM-DD>/<법원코드>/changes_review.jsonl`, `media_mentions.jsonl`, `alerts.jsonl`, `status.json`.
- 중앙 공통 실행 모듈(`run_morning.py`, `s1_…`~`s6_…`, `court_client.py`)은 수2호가 관리한다. 법원봇은 법원 사이트에 접속하지 않는다.
