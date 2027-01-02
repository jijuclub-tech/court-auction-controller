# 새벽 파이프라인 실행 절차 (RUNBOOK)

> **임시 제외 (2026-12-30):** 2026-12-30 10:46 KST부터 리치빌 1호(3호, DESKTOP-5R67H71, RICH1)는 당분간 모든 수집 작업과 배정에서 제외한다. 법원 수집, 외부업체 수집, 부동산 광고·매체 언급 조회를 포함한다. 기존 미완료 몫은 원래 파일에 보존하며 다른 PC에 자동으로 재배정하지 않는다. 같은 IP 제한은 유지한다. 재개는 한영님의 별도 지시 후에만 한다. 아래 리치빌 1호 실행 절차는 재개 전까지 실행하지 않는다.

시각은 모두 한국시간(KST). 기준: 한영님 2026-12-29 11:44 (06:00 시작, 08:00 전 서비스 반영), 11:55 (법원 사이 2~3분 유지, 08시 전 못 끝낸 법원은 이후 추가 반영).
작업 폴더: `/workspace/bidguard-shared/ops/daily_morning_pipeline`

## 12/31 실행 — 15호 이월 목록 (2026-12-30 준비)

12/30에 확인했을 때 12/31 배정 파일은 아직 없었고 12/31 15호 몫도 정해지지 않았다. 기존 배정 절차와 12/30 배정 파일은 바꾸지 않았다.

- 이월 목록: pc_worker/carryover/2026-12-31/carryover_15ho.json.
- 남은 130건(의정부 81, 고양 49)은 저장된 매각일이 모두 2026-12-30이어서 12/31 기준으로 130건 모두 제외했다. 현재 이월 대상은 0건이다. 12/30에 15호가 완료한 3건과 이전에 실패한 2건은 다시 배정하지 않는다.
- 리치빌 1호(RICH1)에는 배정하지 않고 실행하지 않는다.

1. 12/31 06:00 전에 기존 절차로 pc_worker/plans/2026-12-31/assign_3ip_morning.json을 만들고 15호 담당 여부를 정한다. 기본 생성 파일은 HO1을 1호로 적는다. 15호가 맡으면 원본을 백업한 뒤 12/30 파일처럼 ips.HO1의 public_ip를 1.247.69.89, machineId를 adb1552f-7dd7-4706-b72a-68c4d722a956, pc를 15호(임시) DESKTOP-MHUN8GD로 바꾸고, HO1 각 항목의 public_ip와 executor_pc도 같게 맞춘다. 15호로 정해지지 않았으면 합치지 않는다.
2. 아래에서 먼저 확인하고, 맞으면 --write를 붙여 별도 파일을 만든다.

       cd /workspace/bidguard-shared/ops/daily_morning_pipeline
       python3 pc_worker/carryover_15ho.py --date 2026-12-31 --used-requests 0
       python3 pc_worker/carryover_15ho.py --date 2026-12-31 --used-requests 0 --write

   --used-requests는 12/31에 15호가 모든 작업 폴더에서 이미 사용한 요청 수의 합이다. 06:00 첫 시작이면 0이다. 15호 자기 몫을 먼저 두고, 중복을 빼고, 공인 IP당 하루 360회와 06:00~07:45(08:00 전) 안에 들어가는 이월 사건만 추가한다. 최신 저장 일정도 다시 확인하므로, 제외했던 사건에 12/31 이후의 새 매각일이 확인되면 그때 다시 후보로 검토한다. 담지 못한 사건은 결과 파일의 carryover.deferred에 남는다.
3. 이월이 0건이면 1번의 기존 배정 파일을 15호의 C:\BIDGUARD\pc_worker_15ho\assign_3ip_morning_15ho_proposal_2026-12-31.json으로 복사한다. 이월이 1건 이상이면 생성 파일 pc_worker/carryover/2026-12-31/assign_3ip_morning_15ho_proposal_2026-12-31.json을 15호의 같은 이름으로 복사한다. 결과는 배정 파일 기준으로 합쳐지므로, 이월이 있으면 중앙 pc_worker/plans/2026-12-31/assign_3ip_morning.json도 백업한 뒤 이 합친 파일로 바꾼다. 합친 파일에는 다른 shard의 기존 배정도 보존된다.
4. 06:00에 15호에서 run_shard_15ho.ps1 -Date 2026-12-31로 실행한다. 먼저 같은 명령에 -DryRun을 붙여 확인한다. 이월 사건을 별도 폴더에서 중복 실행하지 않는다. 합친 배정은 15호의 morning_2026-12-31 한 폴더에서 실행한다.

### 15호 작업 폴더 합산 요청 한도

15호 C:\BIDGUARD\pc_worker_15ho\docs_delta_worker.py와 공유 pc_worker/docs_delta_worker.py는 같은 PC의 아침 작업 폴더와 별도 작업 폴더의 worker_state.json을 날짜별로 합산한다. 합계가 360회에 이르면 다음 요청을 하지 않는다. 다른 폴더에서 차단됐으면 그 대기 시간도 지킨다. 기록 파일을 읽을 수 없으면 시작하지 않는다. 등록된 작업 폴더와 worker_state.json을 옮기거나 지우지 않는다. 15호 원본 백업은 C:\BIDGUARD\pc_worker_15ho\backup_t220_followup_20261230\이다.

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

- s4에서 물건 비고의 단어로 찾은 취하·취소·각하·기각은 _SUSPECTED로 기록하고 지도 상태를 바꾸지 않는다. 법원 원문의 전용 상태값이나 법원 기일내역의 결과가 정확히 일치할 때만 확정으로 반영한다.

## DREAMSYS 지도 반영 (07:45)

아래 날짜는 모두 2026-12-30 예시이다. 다른 날에는 날짜만 바꾼다.
DREAMSYS machineId: **2141b337-6fe9-4ccd-a584-ff8caaaf2448**

### 1. 박스에서 묶음 생성

    cd /workspace/bidguard-shared/ops/daily_morning_pipeline && D=2026-12-30 && bash publish_morning.sh --date "$D" && python3 -c 'import json,sys; d=json.load(open("runs/map_publish_"+sys.argv[1]+".json")); print(d["ok"],d["started_at"],d["transfer"]["sha256"]); sys.exit(0 if d["ok"] else 1)' "$D"

종료 코드 0이면 다음 단계로 간다. 종료 코드 75는 이미 실행 중이라는 뜻이다. 끝난 뒤 다시 실행한다.

### 최신 법원 자료 우선 (2027-01-02 한영님 지시, 아래 기존 규칙보다 우선)

가격(공고 최저가, 감정가, 낙찰가 등), 매각기일, 주소·위치가 겹치거나 다르면 저장된 자료 중 가장 최근에 법원에서 받은 값으로 자동 수정하고 「수정 건수」로 센다. 법원 자료가 아닌 자료는 법원 값을 덮어쓰지 못한다. 법원 근거가 없는 변경은 해당 물건만 이전 값으로 보류하고 나머지는 계속 반영한다.

- 07:45 `publish_morning.sh`, 아침 `start_morning.sh`, 08:00 이후 및 09:30 `resume_after08.sh`가 모두 `publish_to_map.py` → `court_priority.py`를 사용한다.
- 법원 근거는 `snapshots/s1_progress/`의 실제 조회 결과와 법원 매각결과(`courtauction.go.kr`)다. 빈 법원 값은 기존 값을 지우지 않는다.
- 주소: 법원에 기록된 주소가 바뀌었거나, 감정가가 바뀌면서 주소도 달라졌거나, 다른 출처가 기존 주소를 바꾼 경우 최신 법원 주소를 쓴다. 한 물건에 여러 목적물이 있어 목록에 마지막 목적물 주소만 남은 경우까지 기존 대표 주소와 좌표를 일괄 변경하지는 않는다. 주소가 바뀌었는데 새 주소의 좌표가 없으면 이전 주소 좌표를 쓰지 않고 좌표 대기로 둔다.
- 변경 기록(이전 값 → 새 값, 출처, 출처 시각, 기록 시각): 박스 `snapshots/map_guard/court_priority_changes.jsonl`, DREAMSYS `/home/jijuclub/bidguard-naver-map/court_priority_changes.jsonl` 및 각 적용 백업의 `court_changes.jsonl`.
- 집계는 `price_guard_report.json`의 `court_priority`와 DREAMSYS 적용 결과의 `court_priority`에 나온다.
- DREAMSYS도 `apply_morning_bundle.sh`와 `pipeline.py`가 같은 법원 값을 적용·검증한다. SHA-256, 기존 물건 소실, 법원 근거 없는 취하·취소 검사와 자동 백업·복원은 유지한다.
- 시험: `python3 tests_offline_court_priority.py`
- 이번 변경 전 코드: `backups/court_priority_20270102_1338/`. DREAMSYS 코드 백업은 DREAMSYS `~/bidguard-naver-map/backup_court_priority_20270102/`.

### 공고 최저가 자동 보정과 반영 전 중단 (2026-12-30 연결)

start_morning.sh, 07:45의 publish_morning.sh, 08:00 이후 및 09:30에 쓰는 resume_after08.sh는 모두 publish_to_map.py로 묶음을 만든다. prepare_dated_transfer()가 auto_price_guard.py를 자동 실행하므로 묶음마다 수동 보정하지 않는다.

- 같은 물건·같은 매각기일에 법원 공고 최저가가 있으면, 목록 최저가로 바뀐 전송값을 공고 최저가로 되돌린다. 새 물건도 법원 공고값이 확인되면 그 값을 쓴다.
- 유찰·재공고로 매각기일이 뒤로 바뀌고, 그 새 기일의 법원 공고 최저가가 확인되면 새 공고값을 반영한다. 새 기일의 묶음에 목록 최저가만 들어 있으면 새 기일의 공고값으로 보정한다.
- 보정한 전송 파일을 다시 읽어 검사한다. 되돌림이 1건이라도 남거나, 공고값이 충돌하거나, 기준 기록을 읽을 수 없으면 종료 코드 6으로 멈춘다. 이때 DREAMSYS로 복사하거나 반영하지 않는다. 날짜 폴더에 이전 실행의 묶음이 남아 있어도 사용하지 않는다.
- 검사 결과는 /workspace/map_daily_transfer/morning_pipeline/<날짜>/price_guard_report.json에 남는다. 중단되면 같은 폴더에 price_guard_blocked.json이 생기고 runs/map_publish_<날짜>.json의 ok는 false가 된다. 원인을 확인한 뒤 새로 만들어 정상 생성된 파일만 보낸다.
- 다음 묶음의 비교 기준은 snapshots/map_guard/price_ledger.json.gz에 자동 저장된다. 초기값은 12/30 11:28 KST에 DREAMSYS에 반영된 보정 묶음이다. 이 파일을 박스의 보정 전 입력 자료로 다시 만들지 않는다.
- DREAMSYS의 apply_morning_bundle.sh도 실제 지도 DB와 전송 묶음을 먼저 비교한다. 되돌림이 1건이라도 있으면 가져오기 전에 멈춘다(--dry-run 포함).
- 보정은 전송 묶음에만 적용하며 박스 지도 입력 자료와 DB는 기존 방식대로 둔다. 이전부터 지도에 목록 최저가로 남아 있던 과거 물건은 값이 바뀌지 않았으면 그대로 두고, 보고서에 preexisting_list_prices_unchanged로 적는다(12/30 시험 434건).
- 되돌리기: /workspace/t220_followup_20261230/backup/의 원본을 복원한다. DREAMSYS 적용 스크립트 원본은 /home/jijuclub/t220_followup_20261230/apply_morning_bundle.sh.bak이다.

### 2. CopyFromBox로 두 파일 복사

첫 번째:

    machineId: 2141b337-6fe9-4ccd-a584-ff8caaaf2448
    box_path: /workspace/map_daily_transfer/morning_pipeline/2026-12-30/morning_bundle.tar.gz
    computer_path: /home/jijuclub/morning_2026-12-30.tar.gz

두 번째 (첫 번째 복사가 끝난 뒤):

    machineId: 2141b337-6fe9-4ccd-a584-ff8caaaf2448
    box_path: /workspace/map_daily_transfer/morning_pipeline/2026-12-30/verification.json
    computer_path: /home/jijuclub/morning_2026-12-30.verification.json

verification.json에는 묶음과 내부 파일의 SHA-256, 미확인 날짜·법원 상태, 최저가 확인 표시, 검증용 가격 자료가 들어 있다.

### 3. DREAMSYS에서 반영 전 확인 (선택)

    bash /home/jijuclub/bidguard-naver-map/apply_morning_bundle.sh 2026-12-30 --dry-run

### 4. DREAMSYS에서 반영

    bash /home/jijuclub/bidguard-naver-map/apply_morning_bundle.sh 2026-12-30

자동 순서: SHA-256 확인 → 백업 → 가져오기 → 검증 → 실패 시 자동 복원. 표준 출력은 JSON 한 줄이다.

- ok=true, 종료 코드 0: 반영 완료.
- ok=false, restored=true: 검증 실패로 자동 복원됨. total_after 등은 실패 직전 값이고 복원 뒤 값은 restored_state에 있다.
- ok=false, restored=false: errors를 확인한다. 종료 코드 2는 자동 복원 실패이므로 즉시 백업을 확인한다.
- 백업은 /home/jijuclub/bidguard-naver-map/backup_apply_morning_<날짜>_<시각>/에 남으며 자동으로 지우지 않는다. 한 번에 약 100MB가 쌓인다.

검증 기준:
- 홈, /healthz, /api/v1/meta가 모두 HTTP 200이고 서버와 DB의 건수·버전이 같아야 한다.
- 기존 물건이 사라지지 않아야 한다.
- 기존 낙찰가가 사라지거나 값이 바뀌지 않아야 한다. 새 물건과 새 낙찰가는 추가할 수 있다.
- 최저가 변경이 전체의 10%를 넘거나, 공고 최저가가 목록 최저가로 되돌아가면 복원한다.
- 새로 취하·취소·기각으로 바뀐 물건에 법원 직접 상태값 근거가 없으면 복원한다.

### 08:00 이후 이어받기

    cd /workspace/bidguard-shared/ops/daily_morning_pipeline && D=2026-12-30 && bash resume_after08.sh --date "$D"

끝난 뒤 종료 코드가 0인지 확인하고 위 2~4단계를 다시 실행한다. 09:30 반영도 이 절차를 쓰며, 공고 최저가 자동 보정과 반영 전 검사가 똑같이 적용된다. 실패하면 전송하지 않는다.

### 적용 스크립트를 다시 설치할 때만

CopyFromBox:

    machineId: 2141b337-6fe9-4ccd-a584-ff8caaaf2448
    box_path: /workspace/bidguard-shared/ops/daily_morning_pipeline/apply_morning_bundle.sh
    computer_path: /home/jijuclub/bidguard-naver-map/apply_morning_bundle.sh

### 기존 07:59 전송

기존 07:59 전송과 지도 담당 봇의 작업은 변경하지 않는다. 새벽 파이프라인은 /workspace/map_daily_transfer/morning_pipeline/만 사용하고 /workspace/map_daily_transfer/latest.tar.gz는 덮어쓰지 않는다.
기존 지도 동기화와 같은 잠금을 쓰므로 겹치면 나중 작업이 중단된다. 07:59 전에 반영을 끝내고, 다른 동기화가 진행 중이면 끝난 뒤 다시 실행한다.

## 지도 표시

- '미확인' 날짜·법원과 확인 시각은 `data/morning_status/`에 남는다. 지도 화면에는 표시하지 않는다.
- '최저가 확인 필요'는 /workspace/bidguard-shared/ops/court_bid_recommendation/의 price_mismatch_*.csv와 min_price_recheck_*.csv를 읽기만 한다. 대구서부 반올림 차이는 표시하지 않는다.
- CSV 상태 열이 숫자이거나 '법원 재확인: 164,000,000원; 공고값 일치; ...' 형식이면 표시를 풀고 첫 금액만 숫자로 보여 준다. 숫자를 확실하게 읽을 수 없으면 '최저가 확인 필요'를 유지한다.
- s6 지도 CSV 묶음은 `snapshots/map_bundle/`에, s1 진행 파일은 `snapshots/s1_progress/`에 둔다. 지도 daily_sync가 `snapshots/`를 건너뛰기 때문이다. `publish/`에 CSV를 두면 목록 최저가가 지도의 공고 최저가를 덮어쓴다(12/29 리허설에서 5,584건 확인).

## 최저가 재확인 자료와 검사 실패 처리 (2026-12-29)

- 기일별 과거 내역은 현재 지도의 입력으로 쓰지 않는다. naver_auction_map/auction_sources.py는 price_recheck_* 폴더, price_and_schedule_history_* 파일, 기일·기일종류·결과·최저가 열이 있는 CSV/TSV 기일내역을 지도 병합에서 제외한다. 법원 확인 금액은 기존처럼 price_mismatch_*.csv와 min_price_recheck_*.csv에서 읽는다.
- map_guard.py는 재확인 폴더의 법원 원자료를 검증 근거로 계속 읽는다. 검사 기준과 자동 백업·복원은 유지한다.
- 반영 검사가 실패하면 결과의 error_details에 검사 종류별 사건번호와 반영 전·후 값이 나온다. 최저가 되돌림은 errors 문장에도 사건번호와 금액이 나온다.
- 잘못된 자료가 이미 박스의 data/incoming/auction_collected.jsonl에 들어갔으면 원본 파일을 제외하는 것만으로는 복구되지 않는다. collect()가 이전 입력 자료를 유지하기 때문이다. 현재 자료를 먼저 백업하고 정상 백업에서 해당 물건만 복원하며, snapshots/map_guard/reference.jsonl.gz의 해당 상태도 확인한다.
- 13:52 KST 실패 때 사용한 묶음은 다시 보내지 않는다. 수정 후 새로 만든 묶음만 반영한다.

## 예상 소요

- `start_morning.sh`: 06:00~07:45, 최대 약 105분(법원 사이 대기 포함).
- `publish_morning.sh`: 박스 쪽 약 1분(12/29 56초). DREAMSYS 복사·가져오기 약 1분(12/29 적용 스크립트 22초).
- `resume_after08.sh`: 남은 법원 수에 따라 다름. 법원 하나당 대기 2~3분 + 조회.

## 공인 IP 3곳 분산 (2026-12-30 준비, 2026-12-29 작성)

**12/30 적용(12/29 22:02 이후 결정): HO1 몫 167건은 15호(임시)가 실행한다. 1호와 14호는 12/30 새벽 법원에 접속하지 않는다.**

대상 IP: 박스(1·2·4차 법원 조회), 15호(임시) `1.247.69.89`(5차, shard HO1), 리치빌 1호 `116.41.118.161`(5차).
같은 IP의 다른 PC는 06~08시에 법원에 접속하지 않는다. `121.152.189.253`(1호·14호)에서는 어느 PC도 법원에 접속하지 않는다. `116.41.118.161`에서는 리치빌 1호만 맡고 리치빌 2호 수집기는 사건 경계에서 쉰다. 4·5·6·8·10호는 쓰지 않는다.

배정 파일: `pc_worker/plans/<날짜>/assign_3ip_morning.json` (`python3 pc_worker/assign_3ip_morning.py --date <날짜> --write`).
12/30 배정(12/29 12:05 일정 스냅샷, 315사건): 15호(임시) 167건(안산지원 117 + 고양지원 50, shard HO1), 리치빌 1호 148건(의정부지방법원 99 + 고양지원 49), 박스 5차 0건. 중복 0, 누락 0.
박스는 1·2차를 먼저 하므로 5차 몫을 주지 않았다. 박스가 5차를 맡으면 늦게 시작해 08시 전에 못 끝낼 수 있다.

이 배정 파일이 있으면 `start_morning.sh`, `resume_after08.sh`는 박스 중앙 5차(20건)를 건너뛰고, 세 스크립트 모두 `pc_worker/results/<날짜>/`에 복사된 IP별 결과를 합친다(`pc_worker/merge_shards.py`). 배정 파일이 없으면 이전과 똑같이 동작한다.

### 시각별

| 시각 | 할 일 |
|---|---|
| 05:45 | 12/30에는 1호·14호의 기존 TRIAL_OVERRIDE_STOP을 그대로 둔다. 리치빌 2호: `morning_pause_collector.ps1 -Action Place` (CASE_BOUNDARY_STOP, 사건 경계에서 멈출 때까지 기다림, 강제 종료 없음). 1호·14호: `morning_pause_alternating.ps1 -Action Place` (수집기가 멈춘 뒤 TRIAL_OVERRIDE_STOP) |
| 06:00 | 박스 `bash start_morning.sh`. 리치빌 1호 `run_shard_pc.ps1 -Shard RICH1`. 15호(임시) `powershell -NoProfile -ExecutionPolicy Bypass -File C:\BIDGUARD\pc_worker_15ho\run_shard_15ho.ps1 -Date 2026-12-30`. **1호·14호는 HO1을 실행하지 않는다.** 리치빌 2호 수집기가 멈췄는지 확인한 뒤 리치빌 1호를 시작한다 |
| 07:45 | 15호는 `C:\BIDGUARD\pc_worker_15ho\morning_2026-12-30\`를 `pc_worker/results/2026-12-30/HO1/`로 복사. 리치빌 1호의 IP별 결과 폴더(`morning_<날짜>`)를 박스 `pc_worker/results/<날짜>/<IP>/`로 복사한 뒤 `bash publish_morning.sh`와 DREAMSYS 반영 |
| 08:00 | 12/30 1호·14호는 Release로 재개하지 않고 기존 TRIAL_OVERRIDE_STOP을 유지한다. 15호는 남은 HO1 사건을 `run_shard_15ho.ps1 -Date 2026-12-30 -After08`로 이어받는다. 리치빌 2호 `-Action Release`. 12/30 1호·14호는 법원에 접속하지 않는다. 08시 이후 못 끝낸 IP는 자기 남은 사건만 `run_shard_pc.ps1 -Shard <IP> -After08`로 이어받는다 |
| 08:05 | `bash resume_after08.sh` 뒤 결과를 합쳐 다시 반영 |
| 08:10 | 12/30 1호·14호는 제외. PC 안 안전장치 `-Action Safety`: 우리가 둔 정지 파일이 남아 있으면 치우고, 수집기가 없으면 다시 켠다(교대 PC는 교대 규칙을 따름) |
| 09:30 | 08시 이후 이어받기 결과를 다시 합치고 반영 |

한 IP가 차단되면 그 IP는 30분 쉬고, 남은 사건은 다른 IP로 옮기지 않고 08시 뒤 같은 IP가 이어받는다. 우회하지 않는다.
법원과 법원 사이는 120~180초 쉰다(`run_shard.py`).

모의 시험: `python3 pc_worker/tests_offline_3ip.py` (법원 접속 없음).

### 12/30 실행 전 꼭 확인 (2026-12-29 15:50 보완)

- `run_shard_pc.ps1`의 기본 `-Root`는 `C:\Users\user\pc_worker_t205`인데, 리치빌 1호 파일은 `C:\Users\user\pc_worker_t205\morning_prep_20261230`에 있다. 반드시 `-Root "C:\Users\user\pc_worker_t205\morning_prep_20261230" -Date 2026-12-30`을 붙인다. 결과 폴더도 그 아래 `morning_2026-12-30`이다.
- **12/30 적용(12/29 22:02 이후 결정): HO1 몫 167건은 15호(임시)가 실행하고, 1호·14호는 법원에 접속하지 않는다.**
- **12/30에는 23:10 준비 때 1호에 HO1 파일을 올리지 않고, 06:00에도 1호·14호에서 HO1을 실행하지 않는다.** HO1 167건은 15호(임시, machineId `adb1552f-7dd7-4706-b72a-68c4d722a956`)가 `C:\BIDGUARD\pc_worker_15ho`에서 실행한다. 15호에는 배정 파일·기준 스냅샷·실행 스크립트가 이미 있다(12/29 21:55 DryRun 통과). 15호의 pc_worker와 감정평가서 수집기를 동시에 돌리지 않는다.
- `assign_3ip_morning.py --date 2026-12-30 --write`를 다시 실행하면 배정 파일의 HO1 담당 PC 정보가 1호로 되돌아가므로 실행하지 않는다.
- 배정 파일은 12/30분만 있다. `-Action Install`은 매일 반복으로 등록하므로 그대로 쓰면 배정이 없는 날에도 수집기가 2시간 쉰다. 12/30 하루만 도는 일회성(-Once) 예약으로 등록한다.
- 06:00에 같은 IP의 수집기가 아직 돌고 있으면 그 IP의 5차는 시작하지 않는다. 최대 10분만 기다리고, 그래도 돌면 그 몫은 미확인으로 두고 08시 뒤 이어받는다.

## 15호(임시) DESKTOP-MHUN8GD — 12/30 새벽 1호 몫 대체 — **적용(12/29 22:02 이후 결정)**

- PC: **15호(임시)** 삼성 R560 노트북 `DESKTOP-MHUN8GD`, machineId `adb1552f-7dd7-4706-b72a-68c4d722a956`, 공인 IP `1.247.69.89`(다른 수집 PC와 겹치지 않음), 폴더 `C:\BIDGUARD\pc_worker_15ho`.
- 21:49~21:50 KST pc_worker 시험: 12/29 매각 홍성지원 5건, 요청 10회 모두 HTTP 200, 간격 8~12초, 차단 없음.
- 배정안 파일: `pc_worker/plans/2026-12-30/assign_3ip_morning_15ho_proposal.json`. 1호 몫 167건(안산지원 117 + 고양지원 50)을 15호가 조회한다. shard 이름은 `HO1` 그대로라 `run_shard.py`·`merge_shards.py`는 고치지 않는다. 리치빌 1호 148건은 그대로.
- 기존 배정 파일 `pc_worker/plans/2026-12-30/assign_3ip_morning.json`도 HO1 담당을 15호로 바꾼 적용 파일로 교체했다(사건 목록은 동일, 원본 백업 `backups/pc15_20261229/assign_3ip_morning.json.bak`). `merge_shards.py`, `publish_morning.sh`, `resume_after08.sh`는 shard와 사건 목록만 보므로 교체 전 파일로도 15호의 HO1 결과를 합칠 수 있다(오프라인 시험 315/315).
- 되돌리기: `backups/pc15_20261229/`의 원본 배정 파일과 `RUNBOOK.md.bak`을 복원한다.
- 실행 순서(적용 확정):
  1. 23:10 준비: 1호에는 HO1 몫 파일을 올리지 않고, 1호·14호는 법원에 접속하지 않게 둔다. 기존 TRIAL_OVERRIDE_STOP은 해제하지 않는다.
  2. 06:00 15호 실행(machineId `adb1552f-7dd7-4706-b72a-68c4d722a956`):
     `powershell -NoProfile -ExecutionPolicy Bypass -File C:\BIDGUARD\pc_worker_15ho\run_shard_15ho.ps1 -Date 2026-12-30`
     확인만: 같은 명령에 `-DryRun`. 08시 뒤 이어받기: `-After08`.
  3. 07:45 결과 폴더 `C:\BIDGUARD\pc_worker_15ho\morning_2026-12-30\`를 박스 `pc_worker/results/2026-12-30/HO1/`로 복사한 뒤 기존대로 합친다. 결과의 shard 이름이 HO1이라 병합은 기존과 같다.
  4. 15호에서 감정평가서 수집기(피코2)와 pc_worker는 같은 IP이므로 동시에 돌리지 않는다. `run_shard_15ho.ps1`은 감정평가서 수집기가 떠 있으면 시작하지 않는다.
- 15호 주의: 기본 `python`은 Microsoft Store 껍데기다. pc_worker는 `C:\Users\Windows 10\AppData\Local\Programs\Python\Python312\python.exe`로 실행한다(venv python.exe는 자기 자신을 수집기로 보고 시작을 거부함).
- 21:52~21:55 KST 15호에서 `-DryRun` 통과(안산 117, 고양 50, rc 0, 법원 요청 없음).
- DryRun 확인: 21:52 DryRun은 precheck·log·shard_run 파일만 만들었고 progress·결과 파일은 없다. 06:00에는 167건 모두 시작한다(12/29 22:40 KST 재확인). 15호 baseline은 중앙 snapshots/docs_state.json과 같은 3건이며 HO1 사건은 없어 초기 스냅샷으로 저장된다.
- 12/29 야간 훈련(별도 폴더): 60건 시도, 58건 성공, 연결 시간 초과 2건, 차단 없음. 22:39:56 KST 종료. 결과와 비교 기준은 /workspace/bidguard-shared/ops/new_pc_15ho_20261229/night_train_20261229/ (상세 README.md).
- 실측 기준 12/30 15호 예상: 06:00 시작, 법원 간 대기와 10분 휴식 3회 포함 약 07:27 KST 완료, 07:45까지 잔여 0건. 남은 사건은 기존대로 08시 이후 이어받는다.
- 15호 전원: AC 절전·최대절전 모두 0(안 함), 덮개 닫기 아무 것도 안 함. AC 전원을 유지한다.

## 12/29 23:10 내일 새벽 분담 PC 준비 결과 (2026-12-29 23:20 KST)

- 법원 접속 없음. 1호에는 새벽 파일·재시작 예약을 올리지 않았고, 1호의 TRIAL_OVERRIDE_STOP은 건드리지 않음.
- 15호(임시) DESKTOP-MHUN8GD: 온라인. `C:\BIDGUARD\pc_worker_15ho`에 실행 파일과 12/30 배정 파일 있음. SHA-256 기록과 일치: run_shard_15ho.ps1 `5d380d2e…04f8`, run_shard.py `b642f6a4…e660`, docs_delta_worker.py `e540d028…d3a6`, 배정 `assign_3ip_morning_15ho_proposal_2026-12-30.json` `8378b27e…43fd`(박스 제안 파일과 같음, HO1 167건 = 안산 117 + 고양 50), baseline_docs_state.json `bb0e96ca…01e0`(중앙 snapshots/docs_state.json과 같음). 파일이 바뀌지 않아 DryRun은 다시 하지 않음. 야간 훈련 조회는 돌고 있지 않음(night 폴더 마지막 기록 22:39:56, docs_delta_worker·run_shard·수집기 프로세스 없음). 전원: AC 연결, 배터리 100%, AC 절전 0, AC 최대절전 0. 덮개 닫기 설정은 이번 조회에서 값이 나오지 않아 확인 못 함.
- 리치빌 2호 DESKTOP-C1QT20P: 온라인. `C:\BIDGUARD\morning_pause\morning_pause_collector.ps1` 둠(SHA-256 `00240181…44f`, 박스 원본과 같음, UTF-8 BOM). 일회성 예약 등록 23:18 KST, 다시 읽음: T205_MorningPause_1230_0545 Place 시작 2026-12-30 05:45:00+09:00, T205_MorningPause_1230_0800 Release 08:00:00+09:00, T205_MorningPause_1230_0810 Safety 08:10:00+09:00. 모두 Ready, 한 번만 도는 TimeTrigger, Install(매일 반복) 쓰지 않음. 다음 실행 표시는 05:45:45, 08:00:00, 08:10:10. 실행 계정 이후연, 로그온 중일 때만. 배터리로 바뀌면 시작하지 않는 기본값(DisallowStartIfOnBatteries=True). 확인 시각 AC 연결, 배터리 97%. 수집기는 그대로 돌고 있고 강제 종료하지 않음. 정지 파일은 아직 없음(05:45 Place가 둠).
- 14호 DESKTOP-U0J0E1B: 온라인. `C:\BIDGUARD\collector_out\TRIAL_OVERRIDE_STOP` 이미 있음(2026-12-29 19:15:15, 0바이트). CASE_BOUNDARY_STOP도 있음(19:15:34). 그대로 두고 새로 쓰거나 지우지 않음. 재시작 예약 없음(MorningPause·T205 예약 없음). 수집기 프로세스 없음.
- 못 한 것: 15호 덮개 닫기 설정값 확인 못 함. 그 밖에 15호·리치빌 2호 준비 실패 없음.


## 법원 기본자료 배치 (2026-12-30 19:55 KST 한영님 지시로 우선순위 변경)

우선순위는 감정평가서 다운로드가 가장 먼저이고, 그다음이 등기부등본이다. 피코2 수집기는 멈추거나 기본자료로 전환하지 않는다. 법원 기본자료(문건·송달·기일 내역)는 피코2가 없는 PC나 중복 IP PC에서만 받는다. 현재는 피코2가 없는 15호에서만 진행한다. 중복 IP 121.152.189.253(1호·삼성TV·lg15)은 1호가 차단 정지 중이라 지금 띄우지 않으며, 같은 공인 IP에서 법원 프로세스는 한 번에 하나만 둔다. 15호의 하루 요청 한도는 360에서 5000으로 올렸다(360은 12/29 제안값). 15호 야간 실행은 예약 작업으로 05:30 KST에 멈춘다. 자세한 내용: ../pico_free_basic_20261230/README.md. 수정 전 백업: ../pico_free_basic_20261230/RUNBOOK.md.bak_before_1955.

## 2027-01-01 일정 목록에서 빠진 물건의 표시

- 한영님 지시(2027-01-01 16:11 KST)에 따라, 완료된 날짜의 법원 일정 목록에서 빠진 물건은 취소로 추정하지 않는다. 법원에서 확인한 결과가 있으면 실제 상태를 표시하고, 없으면 회색 표시와 「낙찰/취소 확인 중」을 표시한다.
- 2027-01-01의 237건: 18:59 KST 반영 기준 변경 167건, 회색 「낙찰/취소 확인 중」 70건. 목록은 박스 `ops/top100_pipeline_20270101/dropped_237.csv`.
- 이후 매일의 일정 갱신에도 같은 규칙을 적용한다. `daily_morning_pipeline/dropped_schedule.py`가 기록을 `daily_morning_pipeline/snapshots/map_guard/dropped_schedule_status.json`에 누적하고, 박스 daily_sync와 `publish_to_map.py`가 지도 입력에 반영한다. 같은 물건·같은 매각기일의 법원 결과가 저장되면 실제 상태로 바꾸고, 법원 일정에 다시 나타나면 진행으로 되돌린다. 물건과 가격은 유지한다.
- DREAMSYS 반영은 기존 `apply_morning_bundle.sh YYYY-MM-DD --dry-run` 실행 후 같은 명령을 --dry-run 없이 실행한다. 가격 보호, 자동 백업·복원은 유지한다. 확정 근거는 verification.json의 `confirmed_status`에 기록한다.
- 이번 변경 전 백업: DREAMSYS `~/bidguard-naver-map/backup_dropped_status_20270101_170522/`(코드·원래 전송 묶음), 적용 시 자동 백업 `backup_apply_morning_*`; 박스 `/workspace/bidguard-shared/ops/daily_morning_pipeline/backups/dropped_status_20270101/`.

## 2027-01-02 아침 일정 조회 (1/1 21:21 KST 설정)
- 2027-01-02에만 start_morning.sh와 resume_after08.sh의 s1 상한을 340페이지(하루 합계)로 한다. 박스 전체 일일 상한 360페이지는 유지한다.
- 조회 순서: 1/15, 1/16, 1/14, 1/13, 1/12, 1/11, 그다음 나머지 날짜. 이미 확보한 1/4~1/10은 이번에 다시 받지 못해도 이전 자료가 보존된다.
- 백업: backups/before_0102_d14/. 1/3부터는 기존 설정이 적용된다.
