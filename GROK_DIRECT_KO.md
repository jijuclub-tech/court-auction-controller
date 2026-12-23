# 글록봇 직접 연결 시험판

#82 전체 관제기 위에 적용합니다. 운영 S-0.1.2에 변경 파일만 복사하지 마세요. 운영 DB 백업 후 사본에서 기동과 기존 장치 통신을 확인합니다. 원복은 직전 프로그램과 백업 DB를 사용하며 전환 이후 새 기록은 따로 보존합니다.

## 2호 봇 연결

1. 관제기와 지정된 글록봇 한 대에 같은 GROK_DIRECT_TOKEN을 비밀 저장소로 공급합니다. 무작위 32바이트 이상을 hex로 사용하고 관리자·수집기·기존 봇 토큰과 분리합니다. 키가 없으면 직접 수신 경로는 403입니다.
2. 봇 쪽 GROK_CONTROLLER는 https://controller.jijuclub.com 으로 설정합니다. Access 사용 시 CF_ACCESS_CLIENT_ID 및 CF_ACCESS_CLIENT_SECRET도 봇 환경에만 설정합니다. 프록시는 /api/bot/direct/ 하위 POST와 X-Grok-Token을 전달해야 합니다. 로컬 시험만 http://127.0.0.1:포트 를 허용합니다.
3. python3 grok_receiver.py poll 로 접속을 확인하고 관리자 AI 비서단에서 점검을 지시합니다. watch는 60초마다 JSON을 표준 출력으로 보내는 수신 전용 모드입니다. 단독 실행은 글록 클라우드 봇을 깨우지 않습니다.
4. 실제 봇의 60초 루프에서 grok_receiver.process_once(handle)을 호출합니다. handle(id, action, target)은 봇의 기존 점검 함수이며 (상태, 민감정보를 뺀 결과 요약)을 반환합니다. 연결 오류 시 다음 주기에 재접속합니다. 동시 작업자는 한 대만 지정합니다. CLI 사용 시 아래 절차로 동일하게 연동할 수 있습니다.

    python3 grok_receiver.py poll
    python3 grok_receiver.py ack 작업ID
    printf '%s' '실제 확인 결과' | python3 grok_receiver.py result 작업ID DONE

first=true 수신 후 한 번만 점검합니다. 응답 손실 또는 중단으로 ACK가 남으면 이력 확인 후 결과만 다시 보냅니다. DONE, FAILED, BLOCKED를 지원합니다. 점검 항목은 CHECK_CONNECTION 교신, CHECK_UPGRADE 설치판과 가동판 비교, CHECK_STALL 정체 진단입니다. 대상은 controller, fleet, 승인 장치명입니다. 명령 실행과 배포 권한은 제공하지 않습니다.

감독기 설치·업그레이드의 실패, 거부, 불확실 보고는 CHECK_UPGRADE 한 건으로 합칩니다. 미접수 1시간 후 만료되고 마지막 poll 후 150초가 넘으면 미연결로 표시합니다. 수신기 연결 및 완료 회신은 실제 장치 검증과 별개입니다. 보고에 토큰, 개인정보, 원문 로그를 넣지 않습니다.

## 검증

python3 -m unittest -v test_grok_direct

별도 임시 SQLite와 루프백 HTTP에서 검사합니다. 운영 인증, Cloudflare 경유 및 실제 봇 실행은 현장 검증 대상입니다.

## grokq1 보강 (2026-12-23)
- 미접수(PENDING)를 접수(ACK)보다 먼저 반환하여 100건 조회 제한으로 신규 작업이 묻히는 문제를 수정했습니다.
- 관리자 화면은 전체 미접수, 접수, 15분 이상 미완료 ACK 수를 구분합니다. 15분은 알림/진단 기준일 뿐, 기존 ACK의 자동 취소·재실행 조건이 아닙니다. 기존 작업 결과를 늦게 회신할 수 있으며 중복 실행 금지 원칙을 유지합니다.
- `python3 -m unittest -v test_grok_direct test_grok_queue_priority` (기존 5 + 신규 4) 확인. 운영 DB 및 실제 봇 연결은 별도 실기 시험 필요.
