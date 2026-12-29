#!/usr/bin/env bash
# 06:00 새벽 파이프라인 시작. 법원 조회 포함(1~5차) + S6 묶음 생성. 지도 반영은 publish_morning.sh.
# 사용: bash start_morning.sh [--dry-run] [--date YYYY-MM-DD]
set -euo pipefail
cd "$(dirname "$0")"
export TZ=Asia/Seoul
DRY=0; DATE="$(date +%F)"; EXTRA=()
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --date) DATE="$2"; shift ;;
    *) EXTRA+=("$1") ;;
  esac
  shift
done
mkdir -p runs/logs
LOG="runs/logs/start_morning_${DATE}_$(date +%H%M%S).log"
LOCK="runs/.start_morning.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "$(date '+%F %T KST') 이미 실행 중: $LOCK" | tee -a "$LOG"
  exit 75
fi
HM=$((10#$(date +%H%M)))
ARGS=(--date "$DATE" --phase morning --steps 1,2,3,4,5,6 --s1-max-pages 110 --s5-limit 20)
# 3 IP 배정 파일이 있으면 5차는 IP별 작업자(pc_worker)가 맡는다. 박스 중앙 s5(20건)는 같은 사건을 다시 보지 않도록 뺀다.
PLAN="pc_worker/plans/${DATE}/assign_3ip_morning.json"
STEPS_NO5=0
if [ -f "$PLAN" ]; then STEPS_NO5=1; ARGS=(--date "$DATE" --phase morning --steps 1,2,3,4,6 --s1-max-pages 110); fi
if [ "$DRY" = 1 ]; then ARGS+=(--dry-run); fi
{
  echo "$(date '+%F %T KST') start_morning date=$DATE dry_run=$DRY"
  if [ "$DRY" = 0 ] && { [ "$HM" -ge 745 ] && [ "$HM" -lt 800 ]; }; then
    echo "07:45~08:00 반영 구간: 법원 조회 없이 S6만 실행"
    ARGS=(--date "$DATE" --phase morning --steps 6)
  elif [ "$STEPS_NO5" = 1 ]; then
    echo "3 IP 배정 사용: $PLAN (중앙 s5 제외)"
  fi
  python3 run_morning.py "${ARGS[@]}" "${EXTRA[@]}"
  if [ "$STEPS_NO5" = 1 ]; then
    if [ "$DRY" = 1 ]; then
      python3 pc_worker/merge_shards.py --date "$DATE" --plan "$PLAN" --results-dir "pc_worker/results/$DATE" || true
    else
      python3 pc_worker/merge_shards.py --date "$DATE" --plan "$PLAN" --results-dir "pc_worker/results/$DATE" --write || true
      python3 run_morning.py --date "$DATE" --phase morning --steps 6
    fi
  fi
  if [ "$DRY" = 1 ]; then
    python3 publish_to_map.py --date "$DATE" --dry-run
  else
    python3 publish_to_map.py --date "$DATE"
  fi
  echo "$(date '+%F %T KST') end_morning"
} >>"$LOG" 2>&1
echo "log: $(pwd)/$LOG"
