#!/usr/bin/env bash
# BIDGUARD controller recovery T-0.1.0  (run on bidguard-control-pc:  sudo bash controller_recover.sh)
# 1) saves evidence  2) raises the open-file limit and restarts ONLY the controller  3) backs up inbox.sqlite
# It never deletes data, never changes controller code, keys, nginx or the 8771 receiver.
set -u
SVC=court-auction-controller.service
URL=http://192.168.0.17:8770/api/health
INBOX=/home/bidguard-control-pc/aijiju-upload/inbox.sqlite
BACKUP_MOUNT=/srv/bidguard/data
DROPIN_DIR=/etc/systemd/system/$SVC.d
LOG_DIR=/var/log/bidguard-recover
[ "$(id -u)" = 0 ] || { echo "관리자 권한이 필요합니다. 앞에 sudo 를 붙여 주십시오."; exit 1; }
systemctl cat "$SVC" >/dev/null 2>&1 || { echo "이 컴퓨터에는 관제기가 없습니다. 관제기 PC에서 실행해 주십시오. 바꾼 것은 없습니다."; exit 1; }
umask 077
STAMP=$(date +%Y%m%d_%H%M%S); mkdir -p "$LOG_DIR"; LOG=$LOG_DIR/recover_$STAMP.log
say() { echo "$*" | tee -a "$LOG"; }
healthy() { curl -fsS --noproxy '*' -m 5 -o /dev/null "$URL" 2>/dev/null; }

say "[1/3] 지금 상태를 기록합니다"
PID=$(systemctl show -p MainPID --value "$SVC")
if [ "${PID:-0}" -gt 0 ] && [ -d "/proc/$PID" ]; then
  USED=$(ls "/proc/$PID/fd" | wc -l); MAX=$(awk '/Max open files/{print $4}' "/proc/$PID/limits")
  say "  열린 파일·연결: $USED / 한도 $MAX"
  { grep -E '^(State|Threads|VmRSS)' "/proc/$PID/status"
    echo "-- open handle kinds"; ls -l "/proc/$PID/fd" | awk 'NR>1{print $NF}' | sed 's/:\[.*//' | sort | uniq -c | sort -rn | head -20
    echo "-- tcp"; ss -tan 'sport = :8770' 2>/dev/null | awk '{print $1}' | sort | uniq -c
    echo "-- last log"; journalctl -u "$SVC" -n 100 --no-pager 2>/dev/null; } >>"$LOG" 2>&1
  [ "$USED" -ge $((MAX * 9 / 10)) ] && say "  -> 연결 자리가 바닥났습니다. 추정한 원인이 맞습니다." || say "  -> 연결 자리는 남아 있습니다. 응답이 없는 상태였다면 다른 원인입니다."
fi

say "[2/3] 관제기를 살립니다"
RESULT=0
if healthy; then
  say "  이미 정상 응답 중이라 다시 켜지도, 설정을 바꾸지도 않았습니다."
else
  DROPIN=$DROPIN_DIR/90-open-files.conf; EXISTED=0; [ -e "$DROPIN" ] && EXISTED=1
  if [ $EXISTED = 0 ]; then
    mkdir -p "$DROPIN_DIR"; printf '[Service]\nLimitNOFILE=65536\n' >"$DROPIN"; chmod 755 "$DROPIN_DIR"; chmod 644 "$DROPIN"
  fi
  systemctl daemon-reload; systemctl restart "$SVC"
  OK=0; for _ in $(seq 1 30); do healthy && { OK=1; break; }; sleep 1; done
  if [ $OK = 1 ]; then
    say "  정상 응답을 확인했습니다. 새 한도: $(awk '/Max open files/{print $4}' "/proc/$(systemctl show -p MainPID --value "$SVC")/limits")"
  else
    RESULT=1
    if [ $EXISTED = 0 ]; then rm -f "$DROPIN"; systemctl daemon-reload; systemctl restart "$SVC"; fi
    say "  다시 켰지만 30초 안에 응답이 없습니다. 한도 설정은 원래대로 되돌렸습니다."
  fi
fi

say "[3/3] 받은 자료(inbox.sqlite)를 따로 복사하고 검사합니다. 몇 분 걸립니다"
if [ ! -f "$INBOX" ]; then say "  원본 파일을 찾지 못했습니다: $INBOX"; RESULT=1
elif ! mountpoint -q "$BACKUP_MOUNT"; then say "  복사할 디스크가 연결되어 있지 않아 복사하지 않았습니다: $BACKUP_MOUNT"; RESULT=1
else
  python3 -I - "$INBOX" "$BACKUP_MOUNT/inbox_backup" "$STAMP" <<'PY' 2>&1 | tee -a "$LOG"
import hashlib, os, shutil, sqlite3, sys, time
from pathlib import Path
src, out, stamp = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
part = out / ("inbox_%s.sqlite.part" % stamp)
try:
    out.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    if shutil.disk_usage(out).free < size * 2:
        raise RuntimeError("디스크 여유가 부족합니다")
    end = time.monotonic() + 3600
    def tick(status, left, total):
        if time.monotonic() > end:
            raise RuntimeError("한 시간 안에 끝나지 않았습니다")
    a = sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=30)
    b = sqlite3.connect(part)
    a.backup(b, pages=20000, progress=tick, sleep=0.02)   # short read locks: uploads keep working
    a.close()
    if b.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("복사본 무결성 검사 실패")
    count, bad = {}, 0
    for device, digest, data in b.execute("SELECT device, digest, data FROM inbox"):
        count[device] = count.get(device, 0) + 1
        bad += hashlib.sha256(data).hexdigest() != digest
    b.close()
    if bad:
        raise RuntimeError("내용이 지문과 다른 파일 %d건" % bad)
    final = part.with_suffix("")
    os.replace(part, final)
    print("  복사·검사 완료: %s" % final)
    print("  파일 %d건 모두 지문 일치 (%s), %.2f GB" % (sum(count.values()), ", ".join("%s %d" % x for x in sorted(count.items())), final.stat().st_size / 1e9))
except Exception as exc:
    if part.exists():
        part.unlink()
    print("  복사 실패: %s. 원본은 그대로입니다." % exc)
    sys.exit(1)
PY
  [ "${PIPESTATUS[0]}" = 0 ] || RESULT=1
fi
say ""
[ $RESULT = 0 ] && say "모두 끝났습니다." || say "끝나지 않은 항목이 있습니다. 위 내용을 그대로 보내 주십시오."
say "기록: $LOG"
exit $RESULT
