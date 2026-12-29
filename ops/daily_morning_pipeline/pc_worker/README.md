# pc_worker — 5차(당일 매각 물건 문건·송달·기일내역) PC 분산

작성: 수2호 / 2026-12-29 KST. 기존 파이프라인 파일은 고치지 않았다. 이 폴더의 새 파일만 추가했다.

## 파일
- `docs_delta_worker.py`: 표준 라이브러리만 쓰는 PC 작업자. 법원 1곳의 사건 목록을 받아 문건·송달(`selectDlvrOfdocDtsDtl.on`)과 기일내역(`selectCsDtlDxdyDts.on`)을 조회한다. 브라우저·피코2를 쓰지 않는다.
- `plan_split.py`: 저장된 일정 스냅샷으로 당일 법원을 공인 IP별로 나눈다. 법원 접속 없음.
- `plans/<날짜>/split_<N>ip.json`: 계획 결과(데이터, GitHub에는 올리지 않음).

## 작업자가 지키는 것
- 시작 전 확인, 하나라도 걸리면 법원에 접속하지 않고 종료코드 2:
  - 이 PC에 기존 법원 수집기 프로세스(`court_collector_comprehensive.py` 등)가 있으면 거부. 감독기는 제외.
  - `C:\BIDGUARD\ip_lock` 등 IP 잠금 파일이 15분 안에 갱신됐으면 거부.
  - `STOP_IP_<IP>.json`, `block.flag`, `BLOCK_COOLDOWN`, `STOP` 이 있으면 거부.
  - 최근 러너 로그의 `BLOCK_WAIT` 뒤 30분이 지나지 않았으면 거부.
  - 작업자 자신의 이전 차단 기록(`worker_state.json`)이 30분 안이면 거부.
  - 같은 PC에서 작업자 두 개가 동시에 돌지 않도록 잠금.
- 같은 법원 안 요청 간격 8~12초. 한 작업자는 법원 1곳만 맡으므로 법원 이동이 없다.
- 연속 120요청 또는 16분 뒤 10분 휴식. IP당 하루 360요청(준비 요청 포함).
- HTTP 403/429, ipcheck=false, 차단 문구, 로봇 확인, JSON이 아닌 응답 → 즉시 중단(종료코드 3), 재시도·우회 없음, 30분 차단 기록.
- 연결 오류는 재시도하지 않고 그 사건을 실패로 기록한 뒤 다음 사건. 10분 안 3회면 중단.
- 07:45~08:00 KST 요청 중지. `--deadline HH:MM` 이후 새 요청 안 함.
- 사건마다 결과·진행 파일을 저장한다. 다시 실행하면 처리한 사건을 건너뛴다(이어받기).
- 기준 스냅샷(`--baseline`, s5 `snapshots/docs_state.json` 형식) 또는 이전 실행 값과 비교해 `CHANGED` / `UNCHANGED` / `INITIAL_SNAPSHOT`.

## 한계
- 같은 공인 IP의 **다른 PC**에서 수집기가 도는지는 이 PC에서 직접 볼 수 없다. NAS(X:, Z:) IP 잠금 폴더가 연결돼 있으면 확인하지만, 연결돼 있지 않으면 사람이 같은 IP의 다른 PC 상태를 확인해야 한다.
- 기존 수집기가 이 PC에서 돌고 있으면 항상 거부한다. 수집기가 차단 대기 중이거나 쉬는 중이어도 프로세스가 남아 있으면 시작하지 않는다.

## 사용 예
```
python docs_delta_worker.py --cases plans\2026-12-30\split_3ip.json --shard IP1 --baseline baseline_docs_state.json --deadline 07:45 --check-only
pythonw docs_delta_worker.py --cases plans\2026-12-30\split_3ip.json --shard IP1 --baseline baseline_docs_state.json --deadline 07:45
python plan_split.py --date 2026-12-30 --date 2027-01-04 --date 2027-01-05 --date 2027-01-06 --write
```

## v0.1.1 (2026-12-29 13:07 KST)
- 13:02:51 KST 리치빌 1호 시험에서 준비 요청 `GET /pgj/index.on` 이 HTTP 500 으로 멈춰 사건 조회를 하지 못했다. `court_client.py`/`s5_docs_delta.py` 는 첫 화면 GET 없이 사건 POST 부터 보내고 12:05~12:18 에 HTTP 200 을 받았다. 그래서 준비 GET 을 없애고 s5 와 같은 POST 부터 시작하게 했다.
- HTTP 500 이상이면 다음 사건으로 넘어가지 않고 즉시 멈춘다.
