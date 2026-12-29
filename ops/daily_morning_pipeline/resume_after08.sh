#!/usr/bin/env bash
# 08:00 이후 이어받기. 못 끝낸 날짜·법원을 이어서 조회하고 S6·지도 묶음을 다시 만든다.
# s1은 하루 합계 110페이지, s5는 하루 합계 20건(40페이지)을 넘지 않는다.
# 사용: bash resume_after08.sh [--dry-run] [--date YYYY-MM-DD]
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
LOG="runs/logs/resume_after08_${DATE}_$(date +%H%M%S).log"
exec 9>"runs/.start_morning.lock"
if ! flock -n 9; then echo "아침 실행이 아직 돌고 있음" | tee -a "$LOG"; exit 75; fi
HM=$((10#$(date +%H%M)))
{
  echo "$(date '+%F %T KST') resume_after08 date=$DATE dry_run=$DRY"
  if [ "$DRY" = 0 ] && [ "$HM" -lt 800 ]; then
    echo "08:00 전에는 이어받기를 실행하지 않음"
    exit 3
  fi
  PLAN="pc_worker/plans/${DATE}/assign_3ip_morning.json"
  S25="1,2,5,6"
  if [ -f "$PLAN" ]; then
    # 3 IP 배정: 중앙 s5 대신 각 IP가 자기 남은 사건만 이어받는다(다른 IP 몫을 가져오지 않음).
    S25="1,2,6"
    echo "3 IP 배정 사용: $PLAN (중앙 s5 제외)"
  fi
  if [ -f "$PLAN" ]; then
    if [ "$DRY" = 1 ]; then
      python3 pc_worker/merge_shards.py --date "$DATE" --plan "$PLAN" --results-dir "pc_worker/results/$DATE" || true
    else
      python3 pc_worker/merge_shards.py --date "$DATE" --plan "$PLAN" --results-dir "pc_worker/results/$DATE" --write || true
    fi
  fi
  if [ "$DRY" = 1 ]; then
    python3 run_morning.py --date "$DATE" --phase after08 --steps "$S25" --s1-max-pages 110 --s5-limit 20 --dry-run
    python3 publish_to_map.py --date "$DATE" --dry-run
  else
    python3 run_morning.py --date "$DATE" --phase after08 --steps "$S25" --s1-max-pages 110 --s5-limit 20
    python3 publish_to_map.py --date "$DATE"
  fi
  echo "$(date '+%F %T KST') end_resume"
} >>"$LOG" 2>&1
echo "log: $(pwd)/$LOG"
