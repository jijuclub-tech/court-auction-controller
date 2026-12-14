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

## 범위와 현장 적용

이 변경은 이벤트를 받는 관제기 API와 관리자 화면을 제공합니다. 수집기 실행 파일의 5분 주기 송신기·오류 어댑터, 휴대폰 PWA 푸시 구독은 이 변경만으로 설치되거나 활성화되지 않습니다. 수집기 측 전송 어댑터가 연결되고 운영 서버에 반영되어야 실제 이벤트가 표시됩니다.

이 API는 작업을 다른 PC로 자동 이관하지 않습니다. 반복 429 때 큐를 다른 공인 IP에 안전하게 나누려면 장치별 네트워크 그룹 식별, 같은 공인 IP 동시 실행 방지, 진행 중 작업의 반납/중복 방지 규칙을 별도 중앙 작업 배분 변경으로 구현하고 실제 장치에서 확인해야 합니다. 그 검증 전까지는 자동 이관된다고 표시하지 않습니다.
