# 글록 봇 정기 관제 루틴

관제기는 외부 봇 프로세스를 깨우거나 컴퓨터를 켜지 않습니다. 운영 중인 글록 봇이 이 API를 일정 간격으로 호출해 작업을 가져갑니다. 기본 호출 주기는 5분이며, 관제기는 봇의 마지막 접속 시각을 기록합니다.

## 연결 주소

모든 요청은 HTTPS를 사용하고 `X-Bot-Token: $CONTROLLER_BOT_TOKEN` 헤더를 보냅니다.

- `POST /api/bot/heartbeat`: 봇 버전·상태·마지막 실행 시각 보고
- `GET /api/bot/operations?version=<봇버전>`: 미확인 수집기 오류, 10분 이상 미접속 수집기, 현재 승인된 최신 프로그램 버전 조회
- `POST /api/bot/operations/result`: 점검 결과를 operation_id, type, collector, status, result, bot_version 필드로 기록
- `GET /api/admin/bot_status`: 관리자 인증으로 봇 마지막 접속과 설정된 주기 확인

`status`는 `reviewed`, `resolved`, `escalated` 중 하나입니다. 관제기는 봇의 의견만 저장하며, 봇 응답만으로 프로그램을 승인하거나 수집기를 원격 실행하지 않습니다. 프로그램은 관리자가 등록·승인한 SHA-256 파일만 최신 버전으로 제공합니다.

수집기가 보고한 오류와 마지막 접속이 오래된 장비는 같은 operation_id로 중복 발급하지 않습니다. 새 오류 event_id 또는 새 heartbeat 시각은 새 점검으로 잡힙니다.

## 운영 조건

글록 봇이 정지해 있으면 정기 호출도 실행되지 않습니다. 봇 실행 PC에서 서비스 관리자(systemd/작업 스케줄러)가 봇 프로그램을 계속 실행하고, 실패 시 재시작하도록 구성해야 합니다. 이 PR은 관제기 API와 상태 기록을 제공하며 실제 글록 봇 PC의 서비스 등록은 포함하지 않습니다.

수집기 자동 업데이트는 `GET /api/collector/updates`가 전달하는 승인 버전과 `GET /api/collector/update_file/<파일>`의 패키지를 수집기가 받아야 합니다. 수집기 측에서는 SHA-256 확인, 기존 설치기 백업·롤백, 새 버전 자가점검, 재시작까지 연결되어야 자동 설치 완료로 볼 수 있습니다. 다운로드나 저장만 성공한 상태는 설치 완료로 표시하지 않습니다.
