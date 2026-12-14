# 관제기 NAS 전송 총괄 규격 (2026-12-15)

## 역할

관제기가 수집기별 저장 정책, NAS 목적지, 재점검 명령, 파일별 수신 원장과 독립 해시 검증을 관리합니다. 수집기 PC가 실제 파일 복사를 수행합니다. 관제기와 통신이 끊겨도 수집기는 마지막 정책과 미전송 원장을 로컬에 보존해 NAS 전송을 계속해야 하며, 재연결 후 원장을 다시 보냅니다.

관제기는 전송 정책을 배포하고 결과를 검증·집계합니다. 관제기가 꺼진 동안 수집기 PC가 실행하지 않은 파일 복사를 대신 수행할 수는 없습니다.

## 관리자 화면

새 **NAS 전송** 탭에서 수집기별로 다음 정책을 저장합니다.

- 방식: `NAS_DIRECT_WITH_LOCAL_SPOOL`
- Windows 목적지와 관제기 검증용 NAS 상대 경로
- 확인 간격: 60초
- 원본 보존: 항상
- 파일 복사: `.part` 임시 이름 → 원본/사본 SHA-256 및 크기 비교 → 정상 이름으로 변경
- 관제기 연결 중단: 수집기 로컬 원장에 전송 결과를 보관하고 재연결 뒤 일괄 재전송

선택한 수집기에는 **선택 PC에 기존·미전송 파일 재점검** 명령을 대기열에 넣을 수 있습니다. 명령 ACK가 오기 전에는 실행 완료로 표시하지 않습니다.

## 수집기 API

### 정책 가져오기

기존 `GET /api/collector/updates?name=...&rev=...` 응답에 `storage_policy`가 포함됩니다. 설정 revision이 바뀌지 않아도 정책은 매번 내려옵니다.

수집기는 정책을 영구 로컬 저장소에 기록해야 합니다. 이 저장 정책은 관제기 연결이 끊겨도 적용합니다.

### NAS 재점검 명령

기존 업데이트 응답의 `commands` 배열에 `NAS_RESCAN`이 올 수 있습니다. 수집기는 지정 경로 아래에서 기존·미전송 파일을 다시 확인하고, `/api/collector/commands/ack`에 `RECEIVED`와 실행 완료 시 `APPLIED`를 보내야 합니다.

### 전송 원장 재전송

개별 파일:
`POST /api/collector/nas-transfer`

오프라인 동안 쌓인 여러 기록:
`POST /api/collector/nas-transfer/batch`

한 번에 최대 1,000건을 받을 수 있습니다. 각 기록에는 다음 필드가 있습니다.

```json
{
  "event_id": "stable-unique-transfer-event-id",
  "file_name": "case-document.pdf",
  "nas_relative_path": "collector2_out/jiji_deungi/case-folder/case-document.pdf",
  "case_no": "2026타경12345",
  "item_no": "1",
  "doc_type": "registry",
  "sha256": "64-lowercase-hex-characters",
  "size_bytes": 123456,
  "status": "COPIED"
}
```

`event_id`와 본문이 같은 재전송은 중복 전달로 처리합니다. 같은 ID에 다른 본문이 오면 충돌(409)로 거부합니다. NAS 상대 경로는 해당 수집기에게 배정된 상대 경로 안에 있어야 합니다.

## 확인 상태

- `VERIFIED`: 관제기가 실제 마운트된 NAS에서 파일 크기와 SHA-256을 다시 확인
- `REPORTED`: 수집기는 복사를 보고했지만 관제기에서 NAS 파일을 독립 확인하지 못함
- `WAITING`: NAS 연결/복사를 기다림
- `FAILED`: 수집기가 보고한 복사 실패 또는 관제기 검증에서 발견한 불일치

중복 해시 파일은 삭제하지 않고 전송 원장에 보존하며, 같은 해시가 여러 번 보고되었는지 집계합니다.

독립 검증을 쓰려면 관제기 Linux 서버에 NAS를 마운트하고 환경 변수 `BIDGUARD_NAS_ROOT`에 해당 마운트 경로를 지정해야 합니다. 미설정 또는 미마운트 상태에서 전송 보고는 `VERIFIED`로 표시하지 않습니다.

## 2호기 등기부 폴더 값

사용자가 지정한 Windows 목적지는 다음과 같습니다.

- Windows 목적지: `Z:\HDD1\BIDGUARD\collector2_out\jiji_deungi\`
- NAS 상대 경로: `collector2_out/jiji_deungi`

관리자는 화면에서 실제로 등록된 2호기 이름을 선택하고 경로를 확인한 뒤 정책을 저장합니다. 수집기 이름을 추측해 자동 지정하지 않습니다.

기존 36개 파일의 실제 복사는 선택 PC의 NAS 재점검 명령을 수집기가 실행해야 합니다. 이 컨트롤러 저장소는 정책과 원장·검증 API를 제공합니다. 수집기 측 캐시·복사 감시·재전송·ACK 연결이 아직 없다면 해당 PC의 기능 업데이트가 선행되어야 하며, 이 화면만으로 파일이 복사되었다고 간주하지 않습니다.
