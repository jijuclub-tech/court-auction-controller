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

- s4에서 물건 비고의 단어로 찾은 취하·취소·각하·기각은 _SUSPECTED로 기록하고 지도 상태를 바꾸지 않는다. 법원 원문의 전용 상태값이나 법원 기일내역의 결과가 정확히 일치할 때만 확정으로 반영한다.

## DREAMSYS 지도 반영 (07:45)

아래 날짜는 모두 2026-12-30 예시이다. 다른 날에는 날짜만 바꾼다.
DREAMSYS machineId: **2141b337-6fe9-4ccd-a584-ff8caaaf2448**

### 1. 박스에서 묶음 생성

    cd /workspace/bidguard-shared/ops/daily_morning_pipeline && D=2026-12-30 && bash publish_morning.sh --date "$D" && python3 -c 'import json,sys; d=json.load(open("runs/map_publish_"+sys.argv[1]+".json")); print(d["ok"],d["started_at"],d["transfer"]["sha256"]); sys.exit(0 if d["ok"] else 1)' "$D"

종료 코드 0이면 다음 단계로 간다. 종료 코드 75는 이미 실행 중이라는 뜻이다. 끝난 뒤 다시 실행한다.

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

끝난 뒤 위 2~4단계를 다시 실행한다.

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

대상 IP: 박스(1·2·4차 법원 조회), 1호 `121.152.189.253`(5차), 리치빌 1호 `116.41.118.161`(5차).
같은 IP의 다른 PC는 06~08시에 법원에 접속하지 않는다. `121.152.189.253`에서는 1호만 맡고 14호는 쉰다. `116.41.118.161`에서는 리치빌 1호만 맡고 리치빌 2호 수집기는 사건 경계에서 쉰다. 4·5·6·8·10호는 쓰지 않는다.

배정 파일: `pc_worker/plans/<날짜>/assign_3ip_morning.json` (`python3 pc_worker/assign_3ip_morning.py --date <날짜> --write`).
12/30 배정(12/29 12:05 일정 스냅샷, 315사건): 1호 167건(안산지원 117 + 고양지원 50), 리치빌 1호 148건(의정부지방법원 99 + 고양지원 49), 박스 5차 0건. 중복 0, 누락 0.
박스는 1·2차를 먼저 하므로 5차 몫을 주지 않았다. 박스가 5차를 맡으면 늦게 시작해 08시 전에 못 끝낼 수 있다.

이 배정 파일이 있으면 `start_morning.sh`, `resume_after08.sh`는 박스 중앙 5차(20건)를 건너뛰고, 세 스크립트 모두 `pc_worker/results/<날짜>/`에 복사된 IP별 결과를 합친다(`pc_worker/merge_shards.py`). 배정 파일이 없으면 이전과 똑같이 동작한다.

### 시각별

| 시각 | 할 일 |
|---|---|
| 05:45 | 리치빌 2호: `morning_pause_collector.ps1 -Action Place` (CASE_BOUNDARY_STOP, 사건 경계에서 멈출 때까지 기다림, 강제 종료 없음). 1호·14호: `morning_pause_alternating.ps1 -Action Place` (수집기가 멈춘 뒤 TRIAL_OVERRIDE_STOP) |
| 06:00 | 박스 `bash start_morning.sh`. 리치빌 1호 `run_shard_pc.ps1 -Shard RICH1`. 1호 `run_shard_pc.ps1 -Shard HO1`. 리치빌 2호 수집기가 멈췄는지 확인한 뒤 리치빌 1호를 시작한다 |
| 07:45 | IP별 결과 폴더(`morning_<날짜>`)를 박스 `pc_worker/results/<날짜>/<IP>/`로 복사한 뒤 `bash publish_morning.sh`와 DREAMSYS 반영 |
| 08:00 | 리치빌 2호 `-Action Release`, 1호·14호 `-Action Release`. 08시 이후 못 끝낸 IP는 자기 남은 사건만 `run_shard_pc.ps1 -Shard <IP> -After08`로 이어받는다 |
| 08:05 | `bash resume_after08.sh` 뒤 결과를 합쳐 다시 반영 |
| 08:10 | PC 안 안전장치 `-Action Safety`: 우리가 둔 정지 파일이 남아 있으면 치우고, 수집기가 없으면 다시 켠다(교대 PC는 교대 규칙을 따름) |
| 09:30 | 08시 이후 이어받기 결과를 다시 합치고 반영 |

한 IP가 차단되면 그 IP는 30분 쉬고, 남은 사건은 다른 IP로 옮기지 않고 08시 뒤 같은 IP가 이어받는다. 우회하지 않는다.
법원과 법원 사이는 120~180초 쉰다(`run_shard.py`).

모의 시험: `python3 pc_worker/tests_offline_3ip.py` (법원 접속 없음).
