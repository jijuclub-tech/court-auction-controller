# 관제기 수집기 이벤트 보고 계약

**대상 관제기 판:** `S-0.1.3-CONTROL+T-v0.3-TELEMETRY`  
**경로:** `POST /api/collector/event`  
**인증:** 승인된 장치별 `X-Collector-Token`

수집기는 실행 상태를 약 5분마다 `kind=status`로 보고하고, 파일 전송·버전 변경은 발생 즉시 보고합니다. 오류는 발생 즉시 보고합니다. 관제기는 이 기록을 관리자 화면의 **수집기 → 최근 상태·파일·오류 보고**에 표시합니다.

## 요청 예시

상태 보고:

```json
{
  "name": "collector-01",
  "event_id": "collector-01:20261214T130000Z:status",
  "kind": "status",
  "state": "running",
  "version": "T_v0.1.3",
  "court_id": "court-seoul-central",
  "case_no": "2025타경12345"
}
```

전송 완료 보고:

```json
{
  "name": "collector-01",
  "event_id": "collector-01:20261214T130100Z:file-1",
  "kind": "file_transfer",
  "state": "running",
  "version": "T_v0.1.3",
  "result": "success",
  "file_name": "2025타경12345.pdf",
  "court_id": "court-seoul-central",
  "case_no": "2025타경12345",
  "size_bytes": 182340,
  "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

오류 보고:

```json
{
  "name": "collector-01",
  "event_id": "collector-01:20261214T130200Z:error-1",
  "kind": "error",
  "state": "waiting",
  "version": "T_v0.1.3",
  "error_code": "RATE_LIMIT",
  "error_summary": "뷰어 429 감지, 30분 대기 중"
}
```

요청 헤더에는 `Content-Type: application/json`과 장치 토큰을 보냅니다. `event_id`는 재전송 때도 같은 값을 사용해야 합니다. 같은 장치·ID·내용을 다시 보내면 `DUPLICATE_DELIVERY`로 승인하고, ID를 다른 내용에 재사용하면 HTTP 409로 거부합니다. PDF 본문, 절대 저장 경로, 비밀번호, 쿠키, API 키는 보내지 않습니다.

## 글록 호출 조건

평상시 상태·파일·버전 보고, 자동 복구 중인 오류, 429 대기는 AI 호출을 만들지 않습니다. 자동 복구가 끝났는데도 작업기가 멈춘 경우에만 아래처럼 보냅니다.

```json
{
  "kind": "error",
  "state": "stopped",
  "needs_grok": true,
  "error_code": "AUTO_RECOVERY_EXHAUSTED",
  "error_summary": "안전 복구를 모두 시도했으나 수집을 재개하지 못함"
}
```

관제기는 기존 `/api/bot/asks` 대기열에 3단계 검토 요청을 추가합니다. Grok 봇이 대기열을 가져가는 구조이며, 이 API가 외부 AI를 직접 호출하지 않습니다. 사용자 알림은 기존 `NOTIFY_URL` 설정이 있을 때 전송합니다.

## 관제기 원격 제어

기존 `GET /api/collector/updates?name=&rev=` 응답에 `commands` 배열을 포함합니다. 명령은 `PAUSE_AT_CASE_BOUNDARY`(사건 뒤 멈춤), `RESUME`, `STOP_AT_CASE_BOUNDARY`(사건 뒤 종료), `REPORT_NOW`(즉시 상태 보고)입니다. 수집기는 명령 ID를 중복 실행하지 말고 처리 결과를 `POST /api/collector/commands/ack`로 회신해야 합니다. 응답이 없으면 관제기가 같은 명령을 다시 보냅니다. 관리 화면에는 현재 사건·단계·성공/실패·남은 큐·최근 로그와 명령 확인 상태가 표시됩니다.

관제기 명령 API는 추가됐지만, 수집기 프로그램이 `commands` 응답을 읽고 사건 경계에서 적용한 뒤 ACK하는 연결은 별도 작업입니다. 연결 전에는 버튼 명령이 실제 PC를 제어하지 않습니다.

## 범위와 현장 적용

이 변경은 이벤트를 받는 관제기 API와 관리자 화면을 제공합니다. 수집기 실행 파일의 5분 주기 송신기·오류 어댑터, 휴대폰 PWA 푸시 구독은 이 변경만으로 설치되거나 활성화되지 않습니다. 수집기 측 전송 어댑터가 연결되고 운영 서버에 반영되어야 실제 이벤트가 표시됩니다.

## PC 장애 시 작업 재분배

요청에는 `event_id`, `job_id`, `lease_epoch`, `error_code`, `request_started`, `source_access_blocked=false`를 보냅니다. `event_id`는 재전송 때 유지합니다. 정상 PC가 새 lease를 받으면 lease epoch가 바뀌어 이전 PC의 늦은 결과 제출은 거절됩니다. 작업 큐는 `work_class=COURT_AUCTION`과 `work_class=OTHER_INFO`를 구분합니다.

`POST /api/collector/jobs/worker-error`는 `PROCESS_CRASH`, `BROWSER_CRASH`, `LOCAL_STORAGE_ERROR`, `LOCAL_NETWORK_ERROR`, `UI_STALLED`, `OUT_OF_MEMORY`, `PICO_DISCONNECTED`, `LOCAL_PC_FAILURE` 등 PC·수집기 자체 오류를 보고합니다. 관제기는 해당 PC의 법원 경매 작업 배정을 멈추고, 동일 작업 ID를 대기열에 되돌려 정상 PC가 이어받게 합니다. lease epoch를 올려 멈춘 PC의 늦은 응답이 새 결과를 덮지 못하게 합니다. 해당 PC는 `work_class=OTHER_INFO` 작업을 받을 수 있습니다. 반복 429로 30분 쉬는 묶음도 `OTHER_INFO` 작업은 계속 요청할 수 있습니다. 관리자 화면에서 오류와 복구 확인을 볼 수 있습니다.

재개는 `POST /api/collector/jobs/health`에 고유 `event_id`, `state=READY`, `checks_ok=true` 보고가 30~300초 간격으로 3회 연속 들어오면 자동 처리합니다. 운영자는 관리자 재개도 할 수 있습니다. 수집기 러너가 이 API를 부르고 실제 다른 정보 작업을 처리하도록 잇는 어댑터는 별도 현장 연결 전까지 가동되지 않습니다.

PC 장애 보고에는 `request_started`와 `source_access_blocked=false`를 넣어야 합니다. 429는 `POST /api/collector/jobs/rate-limit`, 403·IP 차단·CAPTCHA·로그인 요구·점검은 `POST /api/collector/jobs/source-block`으로 보고합니다. 해당 출처 전체의 새 작업을 보류하고, 이미 다른 PC에서 진행 중인 사건은 사건 경계까지 마치게 둡니다. 관리자가 출처 제한 해소를 확인한 뒤 `/api/admin/source-holds/release`로 재개합니다. 다른 공인 IP에서 같은 제한 요청을 재개하지 않습니다. 불명확한 오류는 재분배하지 않고 검토 상태로 둡니다.
