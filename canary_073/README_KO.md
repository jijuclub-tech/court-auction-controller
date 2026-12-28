# BIDGUARD 0.7.3-rc.2 · 현장 검증 후보
운영 자동 배포본 아님. SHA-256은 ZIP 외부 해시 파일과 대조. 서명은 이번 빌드만을 위한 Ed25519 키로 작성. 조직의 운영 서명키가 아니므로 무인 배포 신뢰점으로 등록 금지. 비밀키는 저장하지 않음.
## 순서
1. 관제기 PR #75 db600c785635b25d73e0aacb8a120733370ede39 별도 복제본에 controller.patch를 git apply --check 후 git apply. #80 지시함 API와 관리 화면 포함, #80을 다시 적용하지 않음. 운영 DB/서비스 변경 없이 CONTROLLER_DATA를 별도 시험 폴더로 지정. python3 -m unittest discover -p 'test_*.py' 실행. 운영 이관 전 코드, 설정과 SQLite 온라인 백업 및 복구 시험. 기존 #75와 달리 갱신된 관제기가 모든 법원 claim에 허가를 요구함. 운영 공유 큐에 바로 적용 금지.
2. Windows Node 24 LTS와 Python 3.11 이상. LG15의 기존 자격증명과 사용자 프로필은 그대로 사용. 운영 작업이 끝난 순환 경계에서 실행기와 설정, 작업 예약, 로컬 원장 백업. 기존 프로세스와 동시 실행 금지. ZIP을 풀고 release/START.cmd 1번. 27개 로컬 시험, 이전 시험판 경로 보관, 성공 후 active.json 교체. 2번은 별도 시험용 승인 장치 ID와 장치 토큰으로 상태 보고와 지시함 조회만 함. 조회도 last_seen을 갱신함. 실제 ID 동시 사용 금지. Ctrl+C 종료.
3. 3번은 collector-02 전용 관제 연결. 기존 작업을 자동 실행하지 않음. Windows CurrentUser와 일치하는 계정에서 사용. 5번으로 표시된 설치 폴더에서 python -m unittest discover -s tests 후 python lg15_prepare.py "기존 jiji_dj 폴더의 dlrun.py 전체경로" 실행. 인계본 구조를 확인한 뒤 인접한 dlrun_canary_073.py만 생성. 원본 및 rotate.py, 예약 작업 미변경. 현장 승인 뒤 기존 프로세스가 모두 멈춘 순환 경계에서 지지옥션 시간에만 별도 사본을 기존 작업 환경에서 1회 시험. 기존 큐가 여러 건이면 격리 사본에서 시험 사건 1건만 사용. 세 업체 통합 회전은 아직 불가.
4. 관제기 서비스 계정으로만 scoped_dispatch.py 사용. DB 경로는 /var/lib/court-auction-controller/controller.db 고정. 시험 DB로 마운트한 별도 호스트에서만 사용. 관리인 토큰 불필요. 파일 자체는 OS 권한 격리 수단이 아님. 실제 시작 전 장치명, 지시함 및 중복 작업 확인.
    python3 scoped_dispatch.py STATUS
    python3 scoped_dispatch.py REPORT_NOW collector-02 --request-id canary-report-0001
    python3 scoped_dispatch.py START collector-02 --ttl 900
    python3 scoped_dispatch.py PAUSE collector-02
    python3 scoped_dispatch.py RESUME collector-02 --ttl 900
    python3 scoped_dispatch.py EMERGENCY_STOP collector-02
    python3 scoped_dispatch.py DAILY
START/PAUSE 등은 감사 기록이 있는 기한부 정책. REPORT_NOW/NAS_RESCAN은 지시함 3단계 ACK. 현장 긴급 정지는 %LOCALAPPDATA%\BIDGUARD-Control\data\collector-02.stop 파일 생성. 진행 중인 사건 강제 종료 없음. 네트워크 중단 감지는 즉시 또는 최장 75초 유효기간 기준. 장애 해소와 현장 확인 후에만 정지 파일을 별도 보관하고 새 허가 발급. 관제 연결 프로그램의 지시 ACK만으로 실제 실행을 입증할 수 없음.
5. 01·02는 https://192.168.0.17:8443 전용, 03~07은 https://controller.jijuclub.com 전용. 주소와 일치하는 유효한 TLS 인증서 필요. 08·09는 미지정으로 외부 인증 없이는 정지. %LOCALAPPDATA%\BIDGUARD\collector-credentials\cf-access-collector-0N.json 에 dpapi_b64(복호화 후 UTF8 JSON 필드 client_id, client_secret) 또는 client_id_dpapi 및 client_secret_dpapi(필드별 Base64). DPAPI CurrentUser, 추가 엔트로피 없음. 실제 파일 형식 대조 필요. 302/401/403은 로컬 정지 및 복구 후 보고. %LOCALAPPDATA%\BIDGUARD\control-state 의 access-stop-장치명.json이 REAPPROVAL_REQUIRED이고 보고가 확인되면 종료, 원인 조치, 관리자 재승인 후 해당 파일만 보관 폴더로 이동하고 재시작. 인증서 검증 해제 금지.
6. 롤백은 신규 작업 차단 후 사건 종료 대기, 실행 사본과 연결기 종료, 4번으로 직전 시험판 복귀. 첫 설치는 기존 실행기와 예약 작업을 백업대로 복구. 시험 사본을 이전 판에 연결하지 말 것. 원본/키/자료는 삭제하지 않음. 관제기는 기존 코드와 호환되는 일관된 DB 백업으로 격리 복구, 이후 수신 내역 대조. 재접속·버전·자료 해시 확인.
## 미완료/검증 기준
LG15는 법원 배정 제외. 1시간 슬롯은 한국 시각 00시 두인, 01시 옥션원, 02시 지지옥션 순으로 반복. 50건은 업체별 일 목표. 실패 2회 기준은 임시. 업체 대체와 D+1 07시 작업 생성은 정책 원장 단계. 실데이터 자동 입력·3개 업체 실행·실적 확인, 앱별 창 소유권과 최초 화면 재시작, 전체 실행기 상속, 전 장치 제어 명령 ACK, 리더 장애 대체 및 원격 자동 업데이트는 미검증 또는 미연결. 기존 사건상세 어댑터는 내부 숫자 사건 ID만 지원하며 정규화된 타경 번호를 임의 변환하지 않음. 다른 장치 실수집 잠금 유지.
#78 7765456752의 전체 시작, 개별 정지·재개, 단절·복귀, 중복·만료, 권한 거부, 갱신 실패 복구, 실자료 해시 ACK를 장치별로 기록. LG15 통과 전 타 PC 설치 금지. 이후 PC별 작업 일정과 사건·순환 경계에서 백업 후 한 대씩 적용. 실증 결과와 해시, 버전만 보고하고 키와 개인 자료는 제외.
