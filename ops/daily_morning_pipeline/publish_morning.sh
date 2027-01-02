#!/usr/bin/env bash
# 07:45 서비스 반영 준비(박스 쪽). 법원 요청 없음. S6 재생성 → 지도 묶음 생성.
# DREAMSYS 반영은 RUNBOOK.md 의 복사·가져오기 절차로 한다(이 스크립트는 원격 복사를 하지 않는다).
# 2027-01-02: publish_to_map.py -> court_priority.py. 가격·주소·위치는 최신 법원 자료 우선,
# 수정 내역은 snapshots/map_guard/court_priority_changes.jsonl 에 기록한다.
# 사용: bash publish_morning.sh [--dry-run] [--date YYYY-MM-DD]
set -euo pipefail
cd "$(dirname "$0")"
export TZ=Asia/Seoul
DRY=0; DATE="$(date +%F)"
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --date) DATE="$2"; shift ;;
  esac
  shift
done
mkdir -p runs/logs
LOG="runs/logs/publish_morning_${DATE}_$(date +%H%M%S).log"
exec 9>"runs/.publish_morning.lock"
if ! flock -n 9; then echo "이미 실행 중" | tee -a "$LOG"; exit 75; fi
{
  echo "$(date '+%F %T KST') publish_morning date=$DATE dry_run=$DRY"
  PLAN="pc_worker/plans/${DATE}/assign_3ip_morning.json"
  if [ -f "$PLAN" ]; then
    # 07:45: 복사되어 온 IP별 5차 결과를 먼저 합친 뒤 S6를 다시 만든다.
    if [ "$DRY" = 1 ]; then
      python3 pc_worker/merge_shards.py --date "$DATE" --plan "$PLAN" --results-dir "pc_worker/results/$DATE" || true
    else
      python3 pc_worker/merge_shards.py --date "$DATE" --plan "$PLAN" --results-dir "pc_worker/results/$DATE" --write || true
    fi
  fi
  if [ "$DRY" = 1 ]; then
    python3 run_morning.py --date "$DATE" --phase morning --steps 6 --dry-run
    python3 publish_to_map.py --date "$DATE" --dry-run
  else
    python3 run_morning.py --date "$DATE" --phase morning --steps 6
    python3 publish_to_map.py --date "$DATE"
  fi
  if [ "$DRY" = 0 ]; then
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps({"court_priority":(d.get("transfer") or {}).get("court_priority")},ensure_ascii=False))' "runs/map_publish_$DATE.json"
  fi
  echo "$(date '+%F %T KST') end_publish"
} >>"$LOG" 2>&1
echo "log: $(pwd)/$LOG"
