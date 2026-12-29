# 새벽 파이프라인 실행 절차 (RUNBOOK)

시각은 모두 한국시간(KST). 기준: 한영님 2026-12-29 11:44 (06:00 시작, 08:00 전 서비스 반영), 11:55 (법원 사이 2~3분 유지, 08시 전 못 끝낸 법원은 이후 추가 반영).
작업 폴더: `/workspace/bidguard-shared/ops/daily_morning_pipeline`

## 하루 순서

| 시각 | 할 일 | 명령 |
|---|---|---|
| 06:00 | 1~5차 법원 조회 + S6 묶음 생성 + 지도 묶음 준비 | `bash start_morning.sh` |
| 07:40 | 새 법원 조회 시작 금지 (이미 보던 법원은 계속) | 프로그램이 자동 적용 |
| 07:45 | 법원 조회 중단 | 프로그램이 자동 적용 |
| 07:45~07:55 | S6 다시 만들고 지도 묶음 준비, DREAMSYS 반영 | `bash publish_morning.sh` 뒤 아래 DREAMSYS 절차 |
| 08:00 이후 | 못 끝낸 날짜·법원 이어받기, 다시 반영 | `bash resume_after08.sh` 뒤 아래 DREAMSYS 절차 |

세 스크립트는 중복 실행을 막고(`flock`), 기록은 `runs/logs/`에 남긴다. `--dry-run`은 법원 요청 없이 계획만 출력한다. `--date YYYY-MM-DD`로 날짜를 지정할 수 있다.

```bash
cd /workspace/bidguard-shared/ops/daily_morning_pipeline
bash start_morning.sh --dry-run --date 2026-12-30
bash publish_morning.sh --dry-run --date 2026-12-30
bash resume_after08.sh --dry-run --date 2026-12-30
```

## 적용된 규칙

- 법원 사이 2~3분 대기 유지. 1차 전국 조회는 법원 이동이 아니어서 8~12초 간격.
- s1은 하루 합계 110페이지. 08시 이후 이어받기도 아침에 쓴 페이지를 빼고 남은 만큼만 쓴다(`snapshots/s1_progress/s1_progress_<날짜>.json`의 `pages_used`).
- s1 날짜 순서, s2·s5 법원 순서는 `court_queue/<날짜>.json`이 있으면 그것을 따르고, 없으면 기존 방식.
- s2 직전 매각일은 `court_queue`의 `previous_sale_date`(월요일·휴일 대응). s2는 확인한 매각일을 `state/s2_confirmed_<날짜>.json`에 적고, s6는 그 파일을 쓴다.
- s5는 하루 합계 20건(사건당 2페이지 = 40페이지).
- removed는 취소·변경으로 쓰지 않는다(`trust_removed: false`).

## DREAMSYS 지도 반영 (오늘 11:46과 같은 방식)

`publish_morning.sh`가 만드는 묶음: `/workspace/map_daily_transfer/morning_pipeline/morning_latest.tar.gz`
상태 파일: `publish/map_morning_status_<날짜>.json`, 화면 표시용 `publish/price_check_display.json`

기존 07:59 전송 파일 `/workspace/map_daily_transfer/latest.tar.gz`는 건드리지 않는다.

1. DREAMSYS 백업: `/home/jijuclub/bidguard-naver-map/backup_morning_<날짜_시각>/`에 `data` 복사.
2. 묶음과 상태 파일을 DREAMSYS `/home/jijuclub/morning_pipeline_latest.tar.gz`, `/home/jijuclub/map_morning_status_<날짜>.json`, `/home/jijuclub/price_check_display.json`으로 복사(CopyFromBox).
3. DREAMSYS:
   ```bash
   cd /home/jijuclub/bidguard-naver-map
   mkdir -p data/morning_status
   cp /home/jijuclub/map_morning_status_<날짜>.json data/morning_status/
   cp /home/jijuclub/price_check_display.json data/morning_status/price_check_display.json
   deploy/daily_map_sync.sh --import-bundle /home/jijuclub/morning_pipeline_latest.tar.gz
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8796/
   curl -s http://127.0.0.1:8796/api/v1/meta
   ```
4. 확인: HTTP 200, `total_items`가 반영 전보다 줄지 않음, 낙찰가 보유 건수가 줄지 않음, `data_version` 증가.
5. 실패하거나 건수·낙찰가가 줄면 백업의 `data/map_items.sqlite`와 `data/incoming/auction_collected.jsonl`을 되돌린다. 서버 감시가 몇 초 안에 다시 읽는다.

## 지도 표시

- '미확인' 날짜·법원과 확인 시각은 `data/morning_status/`에 남는다. 지도 화면에는 표시하지 않는다.
- '최저가 확인 필요'는 `price_mismatch_20261229.csv` 기준, 대구서부 반올림 차이 11건을 뺀 23건. 풍선·상세·목록의 최저가 옆에 표시된다. CSV 상태 열이 '확인 필요'가 아닌 값이면 표시가 풀리고, 그 값이 숫자면 최저가로 보여 준다.
- s6 지도 CSV 묶음은 `snapshots/map_bundle/`에, s1 진행 파일은 `snapshots/s1_progress/`에 둔다. 지도 daily_sync가 `snapshots/`를 건너뛰기 때문이다. `publish/`에 CSV를 두면 목록 최저가가 지도의 공고 최저가를 덮어쓴다(12/29 리허설에서 5,584건 확인).

## 예상 소요

- `start_morning.sh`: 06:00~07:45, 최대 약 105분(법원 사이 대기 포함).
- `publish_morning.sh`: 박스 쪽 약 1분(12/29 리허설 45초). DREAMSYS 복사·가져오기 약 1분.
- `resume_after08.sh`: 남은 법원 수에 따라 다름. 법원 하나당 대기 2~3분 + 조회.
