# 수행률 보고 <YYYY-MM-DD> (22:00 KST)

- 작성: 수2호 · 작성 시각: <YYYY-MM-DD HH:MM> KST
- 기준 문서: `ops/operating_principles/OPERATING_PRINCIPLES.md` (판 <vX.Y>)
- 일정표: `ops/operating_principles/schedule/schedule_<YYYY-MM-DD>.json`
- 원칙: 실측만 적는다. 확인하지 못한 것은 「확인 못 함」.

## 1. 원칙 준수 여부
| 원칙 | 결과(지킴/어김/확인 못 함) | 근거 파일·로그 |
|---|---|---|
| 매각기일 1순위, 1→5차 순서 | | `ops/daily_morning_pipeline/central/<날짜>/stages.json` |
| 06:00 시작, 08:00 전 서비스 반영 | | 단계 기록 시각, `publish/` |
| 일정표에 없는 일 안 함 | | `schedule_today.json` 작업 목록과 결과물 대조 |
| 법원봇 문건·송달·접수 변경 수시 확인 | | `court_bots/<날짜>/<법원코드>/changes_review.jsonl` |
| 매체 언급 하루 1회 | | `media_mentions.jsonl`, `status.json` |
| 1차 권장가(D-7·D-1), 2차 비교, 10% 이상 강화 분석 | | `ops/court_bid_recommendation/round1/`, `round2/` |
| ChatGPT 검수, Claude 기사 후보 | | `review_queue/`, `article_candidates/` |
| 확대 순서(활성 법원봇만) | | `active_court_bots.json` |
| D-14 기본 정보, 15일 이중 수집 | | `ops/collection_rate_14d/latest.md` |
| 법원 실패 물건 외부 업체 이관, 업체 결제 범위 | | 외부 업체 대기열·결과 |
| 같은 IP 법원 프로세스 1개 | | `court/court_bots/court_site.lock`, 수집 로그 |
| 429·비정상 접근: 창 먼저 닫고 30분 대기, 우회 없음, 이미지로 판단 | | 수집 로그, 화면 이미지 |
| 감독기 2종, 2시간 가동 후 10분 점검, 메모리·CPU 70% | | 감독기 기록 |
| 시작프로그램 등록, 오프라인 PC 반복 보고 안 함 | | PC 점검 기록 |
| 오류 GitHub #72 기록 | | 이슈 #72 |
| 키 관리, 파일 삭제 없음, main push·force-push·PR 병합 없음 | | GitHub 상태 |

## 2. 성취율
| 구분 | 일정표 작업 수 | 결과물 있는 작업 수 | 성취율 |
|---|---:|---:|---:|
| 1차 매각기일 | | | |
| 2차 매각결과 | | | |
| 3차 배당 | | | |
| 4차 변경·기각·취소 | | | |
| 5차 문건·송달 | | | |
| 반영(08:00 전) | | | |
| 권장가 1차·2차 | | | |
| 문건 수시·매체 | | | |
| 수집 | | | |
| 합계 | | | |

## 3. 반성
- 

## 4. 개선과 프로그램 업데이트
- 개선:
- 프로그램 업데이트(PR 링크, 병합하지 않음):
- 백서 개정 여부:
