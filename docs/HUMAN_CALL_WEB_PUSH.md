# 관제기 사람 호출과 BIDGUARD Web Push

장치 인증을 마친 수집기가 관제기에 장애를 접수하면, 관제기는 기존 BIDGUARD Web Push 콘솔의 SQLite 티켓을 생성합니다. 기존 콘솔의 VAPID 작업자가 등록된 관리자 Chrome에 알림을 보내며, 알림에서 해당 콘솔을 엽니다. 관제기 8443의 기존 관리 화면은 `/admin`에서 열 수 있습니다.

## 관제기 설치 조건

- 관제기와 `BIDGUARD_PWA_WebPush_T_v0.3.0`의 단일 워커를 같은 호스트에서 실행합니다. 두 서비스에서 동일한 `CENTRAL_DB_PATH` 절대경로와 `ENCRYPTION_KEY`를 사용합니다. SQLite는 로컬 디스크에서 사용하며 기존 DB를 복사할 때는 SQLite 백업 기능을 사용합니다.
- 관제 서비스 환경에 `HUMAN_CALL_ADMIN_ID`를 기존 PWA 등록 사용자로 지정하고, `PYTHONPATH`에 해당 배포본의 `shared_hitl.py`가 있는 디렉터리를 지정합니다. 관제 서비스의 Python에서도 해당 모듈과 cryptography를 읽을 수 있어야 합니다. 알림은 기존 PWA 서비스의 VAPID 설정 및 Chrome 구독을 사용합니다.
- 수집기의 요청은 관제기 HTTPS 주소로 보냅니다. 생성 및 조회에는 관제기에 승인된 수집기 이름과 기존 장치 토큰이 필요합니다.
- 보안 확인, 인증 화면, 민감정보 입력은 현장 사용자에게 인계합니다. 자동화가 허용된 일반 팝업이나 안내 화면을 요청할 때는 민감정보가 가려진 PNG와 원래 좌표계를 사용합니다. 관리자 콘솔에서 **단순 터치(클릭)만**을 선택합니다.

## 수집기 API

| 단계 | 요청 | 결과 |
|---|---|---|
| 접수 | POST `/api/collector/human-calls` | 같은 장치·호출 ID·화면 ID의 중복 접수는 기존 호출을 반환합니다. |
| 결과 조회 | GET `/api/collector/human-calls/<call_id>?name=<collector>` | `PENDING`, `SOLVED`, `APPLIED`, `FAILED` 및 적용 대기 시각을 반환합니다. |
| 적용권 요청 | POST `/api/collector/human-calls/<call_id>/claim` | 해당 화면에 대한 클릭 명령을 한 번 전달합니다. |
| 처리 결과 | POST `/api/collector/human-calls/<call_id>/receipt` | `APPLIED`, `FAILED`, `SCREEN_CHANGED` 중 실제 결과를 기록합니다. 동일 영수증 재전송은 안전합니다. |

`X-Collector-Token` 헤더를 사용합니다. 생성 본문은 `name`, UUID `call_id`, UUID `screen_id`, `reason`(POPUP, NOTICE, COMMON_UI), `source_app`(court_auction, collector), `screen_resolution`([너비, 높이]), `screenshot_base64`(2 MiB 이하 PNG)입니다. 적용권 요청에는 `name`, `screen_id`를, 영수증에는 여기에 `result`를 추가합니다. `human_call_client.cjs`에 같은 계약으로 요청하는 Node.js 클라이언트가 있습니다.

수집기는 호출 전에 작업을 멈추고 호출 ID를 보관합니다. 현재 화면 ID를 확인한 뒤 적용권을 요청하고, 클릭 직전에도 같은 화면인지 확인합니다. 실제 적용의 결과를 로컬에 보존하고 영수증을 전송합니다. 작업 재개는 `APPLIED` 수신을 기준으로 합니다. 적용권 응답이나 실제 실행 결과가 불명확하면 작업을 일시정지하고 저장된 실행 결과를 대조합니다. 이 호출 경로는 관리자 조작을 학습 패턴으로 활성화하지 않습니다.

15분 동안 응답이 없으면 호출을 만료 처리합니다. 법원경매 호출의 무응답 시 `retry_after`에는 만료 시각에서 15분을 더한 시각을 반환합니다. 수집기 실행기가 해당 창을 닫고 재시작 시각을 적용하는 통합은 별도 배포 점검 항목입니다.

## 인수 확인

임시 DB에서 `PYTHONPATH=<PWA 배포본 디렉터리> python3 -m unittest -v test_human_call_bridge`를 실행합니다. 실기에서는 승인된 수집기가 일반 안내 화면 한 건을 보내고 Galaxy Chrome에서 알림을 열어 클릭을 승인합니다. 같은 호출 ID가 `PENDING → SOLVED → APPLIED`로 바뀌고 원래 수집 작업이 한 번만 다시 시작되는지 확인합니다. 알림 구독, HTTPS 원본, 실제 수집기 적용 결과는 테스트 장비에서 확인합니다.
