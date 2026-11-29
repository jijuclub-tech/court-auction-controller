# 사람호출 — Google FCM 웹 푸시 + 별도 BIDGUARD 사람호출 PWA (T v0.1.0, 2026-11-30)

Jiju-01 이슈 #507. PR #64(`human_call_bridge.py`) 위에 증분. **미병합·NOT_DEPLOYED. FCM 실발송·Galaxy S22 Ultra 실기기 수신 미검증.**

## 무엇이 바뀌나 / 바뀌지 않나
| 구분 | 내용 |
|---|---|
| 보존 | 수집기 → 관제기 `calls`/`sync_tickets` → 기존 `NOTIFY_URL` 웹훅(텔레그램 연결 포함) → 관리인 응답 → 수집기 폴링·재개. 기존 `/admin` 화면, #64 브리지·콘솔(VAPID) 경로. 기존 SQLite 표(learned_patterns·saved_variables·sync_tickets) 구조 변경 없음 |
| 추가 | `human_call_fcm.py`(FCM 발송·기기 등록·PWA API), `hc_pwa/`(별도 PWA, 범위 `/hc/`), 관제기 DB 새 표 3개(`hc_devices`, `hc_push_sent`, `hc_push_log`) — 기존 표와 무관, `CREATE IF NOT EXISTS` |
| 연결 3곳 | `controller.notify()` 맨 앞에서 FCM 도 함께 호출(웹훅 코드 그대로), `_route` 에 `/hc/`·`/api/hc/*`, #64 티켓 생성(201) 때 FCM 호출 |

## 기기·세션 수명주기 (승인 필요 항목으로 명시)
- 새 개념: **사람호출 기기 열쇠**. 관리인 열쇠(`CONTROLLER_ADMIN_TOKEN`)를 휴대폰에서 한 번 입력(HTTPS 필수, 15분 5회 실패 시 잠금) → 기기 전용 열쇠 발급(원문 저장 안 함, 해시만), **30일**(`HC_DEVICE_DAYS`) 뒤 만료, PWA·CLI 로 끊기 가능.
- 수신 대상 = `HUMAN_CALL_ADMIN_ID` 사용자의 활성 기기(현재 호출에 접근 권한이 있는 유일한 사용자 = 관리인). 같은 FCM 토큰이 다른 기기 행에 있으면 옮김.
- 기존 수집기 장치 토큰·관리인 열쇠·#64 콘솔 구독의 수명주기는 바꾸지 않음.

## 알림·응답 규칙
- 푸시: 제목 `BIDGUARD 관제기 — 수집기 사용자 확인 요청`(시험은 끝에 ` (시험)`), 본문 `수집기 <이름> · <종류> · 눌러서 확인`. 사유·사건·화면·개인정보 없음. `Urgency: high`, TTL 15분, 같은 호출은 1회만(`hc_push_sent`), 429/5xx/연결 실패 3회 재시도, 토큰 무효(UNREGISTERED) 시 그 기기 알림 해제. 로그에 토큰 없음.
- 알림 누르면 `/hc/#call=<id>` → 기기 열쇠 확인 뒤 호출 화면.
- 응답(기존 `calls` 경로 재사용): 화면 버전(`created_at`) 일치, 대기 상태, **15분 이내**, 클릭 좌표는 화면 격자 안 — 아니면 거부(409/400). 중복 응답 거부. 기록자 `hc:<기기 앞 8자>`. 직접 입력(아이디·암호)은 기존 규칙대로 관제기 메모리에만, 기록·로그 없음.
- #64 화면 확인 티켓(`sync_tickets`)은 읽기 전용 표시 + 기존 콘솔(`HUMAN_CALL_CONSOLE_URL`)로 연결. 응답 쓰기는 `shared_hitl` 이 저장소에 없어 기존 콘솔 몫으로 둠.

## 설정 (값은 깃허브에 넣지 않음, 관제기 키 금고)
| 이름 | 뜻 |
|---|---|
| `FCM_SERVICE_ACCOUNT_FILE` | Firebase 서비스 계정 JSON **절대경로**(project_id, client_email, private_key) |
| `FCM_WEB_CONFIG_FILE` | 웹 설정 JSON 절대경로: apiKey, projectId, messagingSenderId, appId, **vapidKey**(공개값) |
| `HUMAN_CALL_ADMIN_ID` | 알림 받을 사용자(기본 manager) |
| `CONTROLLER_PUBLIC_URL` | 알림 링크 기준 HTTPS 주소 |
| `HUMAN_CALL_CONSOLE_URL` | (선택) #64 티켓 응답용 기존 콘솔 주소 |
| `HC_DEVICE_DAYS` | 기기 열쇠 유효일(기본 30) |
외부 패키지 추가 없음(표준 라이브러리 + 관제기의 cryptography). 브라우저는 Firebase JS SDK 10.14.1(gstatic) 사용.

## 시험 절차 (대표 실기기)
1. Firebase 콘솔: 프로젝트 → 웹 앱 추가 → 웹 푸시 인증서(VAPID) 생성 → 서비스 계정 키 JSON 발급 → 두 파일을 관제기 키 금고 폴더에 두고 위 설정 지정 → 관제기 재시작.
2. 확인: `python3 human_call_fcm.py status` (토큰은 표시되지 않음).
3. Galaxy S22 Ultra Chrome 에서 `https://<관제기 HTTPS 주소>/hc/` → 관리인 열쇠로 등록 → **알림 켜기** → 메뉴 '홈 화면에 추가'.
4. 시험 발송(그 기기 한 대만): PWA '시험 알림 받기' 또는 `python3 human_call_fcm.py test-push --device <기기 ID 앞 8자리>`.
5. ① PWA 를 닫은 상태 ② 화면 잠금 상태 각각에서 알림 수신 → 알림을 눌러 시험 화면이 열리는지 확인.
6. 실제 호출: 수집기가 관리인 호출을 올리면 알림 → 호출 화면 → 화면에서 자리 선택 → '이 자리 클릭' → 수집기가 기존 폴링으로 받아 피코2 로 클릭.
되돌리기: FCM 설정 두 개를 비우고 재시작(푸시만 멈춤, 기존 경로 그대로) 또는 이 PR 되돌림. 새 표 3개는 남아도 기존 기능에 영향 없음.

## 자동 시험
`python3 -m unittest test_human_call_fcm` — 12개: RS256 서명 검증·OAuth 재사용·푸시 본문에 사유 없음, 토큰 무효·재시도, 정적 PWA·SW 설정 주입, 기기 로그인·5회 잠금·비밀값 해시, 새 호출 시 등록 기기에만 1회 발송·로그에 토큰 없음, 시험 발송은 그 기기만, 화면 버전·범위·중복 응답 거부와 수집기 폴링 결과, 15분 만료 거부, 기기 해제, 기존 웹훅 코드 보존.

## 아직 안 한 것 (#507 중 다음 단계)
수집기 쪽 변경이 필요하거나 원본(`shared_hitl.py`, `BIDGUARD_PWA_WebPush_T_v0.3.0`)이 저장소에 없어 이번에 하지 않음:
- '화면 다시 받기' 부분→확대→창 전체 재캡처(수집기 캡처 엔진·새 응답 종류 필요)
- 휴대폰에 저장된 사이트 로그인 정보 우선 사용, 계좌·전화번호 마스킹 확인/변경
- 로봇 확인 사용자 직접 완료 후 재개 표시, 가상 키보드 좌표 변환
- 클릭 후 결과 확인(현재는 수집기 기존 폴링·보고에 의존), 1회/3회/15분 재시도 규칙의 수집기 상태기계
- 실 FCM 발송, S22 앱 종료·잠금 수신, 피코2 실좌표 클릭 — 실기기 미검증
