#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pc_worker/docs_delta_worker.py — 5차(당일 매각 물건 문건·송달·기일내역) PC 분산 작업자.

표준 라이브러리만 사용. 창 없이(pythonw 또는 CREATE_NO_WINDOW) 동작. 브라우저를 쓰지 않는다.
한 PC(한 공인 IP)는 법원 1곳만 맡는다(법원 이동 없음 → 법원 사이 2~3분 대기 해당 없음).

지키는 규칙
- 같은 공인 IP에서 법원 프로세스 1개: 시작 전에 (1) 이 PC의 기존 법원 수집기 프로세스,
  (2) 로컬·NAS IP 잠금 파일, (3) STOP_IP/block.flag/BLOCK_COOLDOWN, (4) 최근 러너 로그의
  BLOCK_WAIT(30분 안), (5) 자기 작업자 잠금을 확인한다. 하나라도 걸리면 법원에 접속하지 않고 끝낸다.
  기존 수집기·감독기를 끄거나 기존 잠금 파일을 고치지 않는다.
- 같은 법원 안 요청 간격 8~12초(무작위).
- 연속 120요청 또는 16분 뒤 10분 휴식. IP당 하루 360요청(준비 요청 포함).
- HTTP 403/429, ipcheck=false, 차단 문구, 로봇 확인 → 즉시 중단, 재시도·우회 없음. 차단 상태 기록.
- 연결 오류는 재시도하지 않고 그 사건을 실패로 두고 다음 사건으로. 10분 안 3회면 중단.
- 07:45~08:00 KST 법원 요청 중지.
- 사건마다 결과를 저장하므로 중간에 멈춰도 다시 실행하면 처리한 사건을 건너뛰고 이어받는다.
- 이미 저장된 값(기준 스냅샷)과 다른 것만 CHANGED 로 표시. 기준이 없으면 INITIAL_SNAPSHOT.

입력(--cases) JSON 형식
  {"court_code": "B000281", "court": "홍성지원", "cases": [{"sa_no": "...", "case_no": "..."}]}
  [{"court_code": ..., "sa_no": ...}, ...]
  plan_split.py 결과 plans/<날짜>/split_<N>ip.json (--shard IP1 로 자기 몫만)

종료 코드: 0 정상/일부완료, 2 시작 거부(잠금·차단 대기·한도), 3 차단 감지, 4 입력 오류
"""
import argparse
import datetime
import hashlib
import http.cookiejar
import json
import os
import random
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

VERSION = "0.1.1"
BASE = "https://www.courtauction.go.kr"
DLVR = "/pgj/pgj15A/selectDlvrOfdocDtsDtl.on"
DXDY = "/pgj/pgj15A/selectCsDtlDxdyDts.on"
REFERER = BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ15A00.xml"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
KST = datetime.timezone(datetime.timedelta(hours=9))

GAP_MIN, GAP_MAX = 8.0, 12.0
SESSION_MAX_REQ = 120
SESSION_MAX_SEC = 16 * 60
REST_SEC = 10 * 60
DAILY_MAX = 360
BLOCK_WAIT_SEC = 30 * 60  # 한영님 12/29 05:14: 차단·429 뒤 30분 대기
ALERT_KEYWORDS = ("취하", "각하", "기각", "변경", "연기", "정지", "이의", "항고", "배당", "대위변제")
BLOCK_WORDS = (
    "비정상적인 접속", "비정상적인 접근", "보안정책에 의하여 차단", "차단되었습니다",
    "접근이 제한", "접근이 차단", "로봇이 아닙니다", "recaptcha", "captcha",
    "자동입력 방지", "자동입력방지", "court_challenge", "로봇차단",
)
COLLECTOR_MARKERS = ("court_collector", "collector_comprehensive", "bg_court_collector",
                     "court_bot", "run_morning", "s5_docs_delta", "docs_delta_worker")


def now():
    return datetime.datetime.now(KST)


def now_str():
    return now().strftime("%Y-%m-%d %H:%M:%S KST")


def today():
    return now().strftime("%Y-%m-%d")


def sig(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def append_jsonl(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def log(msg):
    sys.stderr.write("[%s] %s\n" % (now_str(), msg))
    sys.stderr.flush()


def load_cases(path, court_code=None, shard=None):
    data = read_json(path)
    if data is None:
        raise ValueError("cannot read cases: %s" % path)
    court_name = None
    rows = []
    if isinstance(data, dict) and "assignments" in data:
        for a in data["assignments"]:
            if shard is not None and a.get("shard_id") != shard:
                continue
            if court_code and a.get("court_code") != court_code:
                continue
            court_name = court_name or a.get("court")
            rows.extend(a.get("cases") or [])
    elif isinstance(data, dict):
        court_name = data.get("court")
        rows = data.get("cases") or []
        if not court_code and data.get("court_code"):
            court_code = data.get("court_code")
    elif isinstance(data, list):
        rows = data
    out, seen, courts = [], set(), set()
    for r in rows:
        cc = r.get("court_code") or court_code
        sa = str(r.get("sa_no") or "").strip()
        if not cc or not sa:
            continue
        if court_code and cc != court_code:
            continue
        courts.add(cc)
        key = "%s|%s" % (cc, sa)
        if key in seen:
            continue
        seen.add(key)
        out.append({"case_key": key, "court_code": cc, "court": r.get("court") or court_name,
                    "sa_no": sa, "case_no": r.get("case_no"),
                    "sale_date": r.get("sale_date") or r.get("sale_date_iso")})
    if len(courts) > 1:
        raise ValueError("one worker handles one court only, got %s" % sorted(courts))
    return (court_code or (next(iter(courts)) if courts else None)), out


def list_python_processes():
    """실행 중인 파이썬 프로세스의 (pid, 명령줄). 읽기만 한다."""
    procs = []
    if os.name == "nt":
        ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' } | "
              "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                                 timeout=60, creationflags=flags).stdout
            txt = out.decode("utf-8", errors="replace")
            if "\ufffd" in txt:
                txt = out.decode("cp949", errors="replace")
            data = json.loads(txt) if txt.strip() else []
            if isinstance(data, dict):
                data = [data]
        except Exception as e:
            return None, "process list failed: %s" % e
        for d in data:
            procs.append((str(d.get("ProcessId")), str(d.get("CommandLine") or "")))
    else:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open("/proc/%s/cmdline" % pid, "rb") as f:
                        cl = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
                    procs.append((pid, cl))
                except Exception:
                    pass
    return procs, None


def check_local_collector(me_pid):
    procs, err = list_python_processes()
    if procs is None:
        return ["collector check unavailable (%s) -> refuse" % err]
    hits = []
    for pid, cl in procs:
        if str(pid) == str(me_pid):
            continue
        low = cl.lower()
        if "supervisor" in low:
            continue
        if any(m in low for m in COLLECTOR_MARKERS):
            hits.append("pid %s: %s" % (pid, cl[:160]))
    return hits


def default_lock_dirs():
    if os.name == "nt":
        return ["C:\\BIDGUARD\\ip_lock", "X:\\VOL1\\Home.bidguard\\ip_lock", "X:\\BIDGUARD\\ip_lock",
                "Z:\\HDD1\\BIDGUARD\\ip_lock"]
    return []


def check_ip_locks(ip, lock_dirs, stale_sec=900):
    reasons, seen_dirs = [], []
    if not ip:
        return ["public IP unknown -> refuse"], seen_dirs
    t = time.time()
    for d in lock_dirs:
        if not os.path.isdir(d):
            continue
        seen_dirs.append(d)
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if name == "%s.lock" % ip:
                age = t - os.path.getmtime(p)
                if age < stale_sec:
                    reasons.append("IP lock held: %s age=%ds" % (p, int(age)))
            if name in ("STOP_IP_%s.json" % ip, "STOP_IP_%s" % ip, "block.flag"):
                mt = datetime.datetime.fromtimestamp(os.path.getmtime(p), KST)
                reasons.append("stop flag present: %s (mtime %s)" % (p, mt.strftime("%m-%d %H:%M")))
    return reasons, seen_dirs


def check_block_wait(out_dirs, within_sec=BLOCK_WAIT_SEC):
    reasons = []
    t = time.time()
    pat = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) KST\][^\n]*BLOCK_WAIT")
    for d in out_dirs:
        if not os.path.isdir(d):
            continue
        for name in ("BLOCK_COOLDOWN", "STOP", "STOP_ALL"):
            if os.path.exists(os.path.join(d, name)):
                reasons.append("%s present in %s" % (name, d))
        logs = []
        for name in os.listdir(d):
            if name.startswith("runner_") and name.endswith(".log") and ".err." not in name:
                p = os.path.join(d, name)
                if t - os.path.getmtime(p) < 6 * 3600:
                    logs.append(p)
        for p in sorted(logs, key=os.path.getmtime)[-3:]:
            try:
                with open(p, "rb") as f:
                    f.seek(0, 2)
                    size = f.tell()
                    f.seek(max(0, size - 200000))
                    txt = f.read().decode("utf-8", errors="replace")
            except Exception:
                continue
            last = None
            for m in pat.finditer(txt):
                last = m.group(1)
            if last:
                ts = datetime.datetime.strptime(last, "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST).timestamp()
                if t - ts < within_sec:
                    reasons.append("BLOCK_WAIT at %s in %s; 30 min not passed" % (last, os.path.basename(p)))
    return reasons


class FileLock:
    def __init__(self, path):
        self.path = path
        self.fh = None

    def acquire(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self):
        if self.fh:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            self.fh.close()
            self.fh = None


def public_ip(timeout=10):
    for u in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            with urllib.request.urlopen(u, timeout=timeout) as r:
                ip = r.read().decode().strip()
                if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
                    return ip
        except Exception:
            continue
    return None


class Blocked(Exception):
    pass


class Stopped(Exception):
    pass


class Client:
    def __init__(self, state_path, log_path, court_code, allow_rest=True, deadline=None):
        self.state_path = state_path
        self.log_path = log_path
        self.court_code = court_code
        self.allow_rest = allow_rest
        self.deadline = deadline
        self.state = read_json(state_path, {}) or {}
        self.requests = 0
        self.conn_errors = []
        ctx = ssl.create_default_context()
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj),
                                                  urllib.request.HTTPSHandler(context=ctx))

    def save(self):
        write_json(self.state_path, self.state)

    def daily(self):
        return int((self.state.get("daily") or {}).get(today(), 0))

    def preflight(self):
        if time.time() < float(self.state.get("blocked_until") or 0):
            raise Stopped("blocked earlier (%s)" % self.state.get("block_reason"))
        if self.daily() >= DAILY_MAX:
            raise Stopped("daily limit %d/%d" % (self.daily(), DAILY_MAX))
        m = now().hour * 60 + now().minute
        if 7 * 60 + 45 <= m < 8 * 60:
            raise Stopped("07:45-08:00 KST: court requests paused")

    def _wait_gap(self):
        last_end = float(self.state.get("last_end") or 0)
        if not last_end:
            return
        need = max(float(self.state.get("last_delay") or 0), GAP_MIN)
        wait = last_end + need - time.time()
        if wait > 0:
            time.sleep(wait)

    def _session_rest(self):
        t = time.time()
        ss = self.state.get("session_start")
        last_end = float(self.state.get("last_end") or 0)
        if ss and last_end and t - last_end >= REST_SEC:
            self.state["session_start"] = None
            self.state["session_pages"] = 0
            ss = None
        if ss and (int(self.state.get("session_pages") or 0) >= SESSION_MAX_REQ or t - ss >= SESSION_MAX_SEC - 10):
            if not self.allow_rest:
                raise Stopped("session limit reached (120 req / 16 min)")
            until = time.time() + REST_SEC
            log("session rest 10 min")
            self.state["rest_until"] = until
            self.save()
            while time.time() < until:
                if self.deadline and now() >= self.deadline:
                    raise Stopped("deadline reached during rest")
                time.sleep(min(30, max(0.1, until - time.time())))
            self.state["session_start"] = None
            self.state["session_pages"] = 0
            self.state["rest_until"] = 0
            self.cj.clear()
            self.save()

    def _mark_blocked(self, reason):
        self.state["blocked_until"] = time.time() + BLOCK_WAIT_SEC
        self.state["blocked_at"] = now_str()
        self.state["block_reason"] = reason
        self.save()
        raise Blocked(reason)

    def _check(self, text, stage):
        low = (text or "").lower()
        for w in BLOCK_WORDS:
            if w.lower() in low:
                self._mark_blocked("%s: block keyword '%s'" % (stage, w))
        if re.search(r"[\"']?ipcheck[\"']?\s*[:=]\s*[\"']?false", low):
            self._mark_blocked("%s: ipcheck=false" % stage)
        try:
            js = json.loads(text)
        except Exception:
            self._mark_blocked("%s: non-JSON response (possible block page)" % stage)
        if isinstance(js, dict):
            d = js.get("data")
            if js.get("ipcheck") is False or (isinstance(d, dict) and d.get("ipcheck") is False):
                self._mark_blocked("%s: ipcheck=false in JSON" % stage)
        return js

    def _count(self, t0):
        if not self.state.get("session_start"):
            self.state["session_start"] = t0
        self.state.setdefault("daily", {})[today()] = self.daily() + 1
        self.state["session_pages"] = int(self.state.get("session_pages") or 0) + 1
        self.save()

    def _finish(self, t1):
        self.state["last_end"] = t1
        self.state["last_delay"] = random.uniform(GAP_MIN, GAP_MAX)
        self.save()

    @staticmethod
    def _ts(t):
        return datetime.datetime.fromtimestamp(t, KST).strftime("%Y-%m-%d %H:%M:%S KST")

    def warm(self):
        self.preflight()
        self._wait_gap()
        t0 = time.time()
        prev_end = float(self.state.get("last_end") or 0)
        self._count(t0)
        status, text, err = None, "", None
        try:
            req = urllib.request.Request(BASE + "/pgj/index.on", headers={"User-Agent": UA})
            with self.opener.open(req, timeout=30) as resp:
                status = resp.status
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            status, err = e.code, "HTTP %d" % e.code
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
        t1 = time.time()
        self._finish(t1)
        self.requests += 1
        append_jsonl(self.log_path, {"started_at": self._ts(t0), "stage": "warm_index", "court_code": self.court_code,
                                     "http_status": status,
                                     "gap_from_prev_end_sec": round(t0 - prev_end, 2) if prev_end else None,
                                     "elapsed_sec": round(t1 - t0, 2), "daily_count": self.daily(), "error": err,
                                     "host": socket.gethostname(), "pid": os.getpid()})
        if status in (403, 429):
            self._mark_blocked("warm_index: HTTP %s" % status)
        if err:
            raise Stopped("warm_index failed: %s" % err)
        low = text.lower()
        for w in BLOCK_WORDS:
            if w.lower() in low:
                self._mark_blocked("warm_index: block keyword '%s'" % w)

    def post(self, path, payload, stage):
        self.preflight()
        if self.deadline and now() >= self.deadline:
            raise Stopped("deadline %s reached" % self.deadline.strftime("%H:%M"))
        self._session_rest()
        self._wait_gap()
        if self.deadline and now() >= self.deadline:
            raise Stopped("deadline %s reached" % self.deadline.strftime("%H:%M"))
        t0 = time.time()
        prev_end = float(self.state.get("last_end") or 0)
        self._count(t0)
        req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"), headers={
            "User-Agent": UA, "Accept": "application/json",
            "Content-Type": "application/json; charset=UTF-8", "Origin": BASE, "Referer": REFERER})
        status, text, err = None, "", None
        try:
            with self.opener.open(req, timeout=30) as resp:
                status = resp.status
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                text = e.read().decode("utf-8", errors="replace")
            except Exception:
                text = ""
            err = "HTTP %d" % e.code
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
        t1 = time.time()
        self._finish(t1)
        self.requests += 1
        append_jsonl(self.log_path, {
            "started_at": self._ts(t0), "stage": stage, "court_code": self.court_code, "http_status": status,
            "gap_from_prev_end_sec": round(t0 - prev_end, 2) if prev_end else None,
            "elapsed_sec": round(t1 - t0, 2), "daily_count": self.daily(),
            "error": err, "host": socket.gethostname(), "pid": os.getpid(),
        })
        if status in (403, 429):
            self._mark_blocked("%s: HTTP %s" % (stage, status))
        if status is not None and status >= 500:
            raise Stopped("%s: HTTP %s -> stop (첫 화면/서버 500 규칙: 30분 뒤 한 번만 다시 확인)" % (stage, status))
        if err and status is None:
            self.conn_errors.append(t1)
            self.conn_errors = [x for x in self.conn_errors if t1 - x < 600]
            if len(self.conn_errors) >= 3:
                raise Stopped("3 connection errors within 10 min")
            raise ConnectionError(err)
        if err:
            raise ConnectionError(err)
        return self._check(text, stage)


def parse_dlvr(js):
    d = (js or {}).get("data") or {}
    docs = [{"date": r.get("ofdocRcptYmd"), "text": r.get("rcptDts"), "result": r.get("rcptRslt")}
            for r in d.get("dlt_ofdocDtsLst") or []]
    serv = [{"date": r.get("dlvrbkRegYmd"), "text": r.get("dlvrDts"), "arrived": r.get("lastDlvrblRchYmd")}
            for r in d.get("dlt_dlvrDtsLst") or []]
    return docs, serv


def _int(v):
    try:
        return int(str(v).replace(",", ""))
    except Exception:
        return None


def parse_dxdy(js):
    d = (js or {}).get("data") or {}
    return [{"item_no": r.get("dspslGdsSeq"), "when": r.get("dxdyTime"), "kind": r.get("auctnDxdyKndNm"),
             "place": r.get("dxdyPlcNm"), "result": r.get("dxdyRslt"),
             "min_price": _int(r.get("tsLwsDspslPrc")), "appraisal": _int(r.get("aeeEvlAmt"))}
            for r in d.get("dlt_dxdyDtsLst") or []]


def diff_list(prev, curr):
    ps = set(sig(x) for x in (prev or []))
    return [x for x in (curr or []) if sig(x) not in ps]


def alert_hits(rows):
    hits = []
    for r in rows:
        txt = " ".join(str(v or "") for v in r.values())
        for kw in ALERT_KEYWORDS:
            if kw in txt and kw not in hits:
                hits.append(kw)
    return hits


def main():
    ap = argparse.ArgumentParser(description="5차 문건·송달·기일 PC 작업자 (법원 1곳)")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--court-code")
    ap.add_argument("--shard", help="plan_split 결과의 shard_id (예: IP1)")
    ap.add_argument("--work-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "work"))
    ap.add_argument("--baseline", help="기준 스냅샷 JSON (s5 snapshots/docs_state.json 형식)")
    ap.add_argument("--date", default=today())
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-requests", type=int, default=0)
    ap.add_argument("--deadline", help="HH:MM (KST) 이후 새 요청 안 함")
    ap.add_argument("--no-dxdy", action="store_true")
    ap.add_argument("--no-rest", action="store_true")
    ap.add_argument("--lock-dir", action="append", default=None)
    ap.add_argument("--collector-out", action="append", default=None)
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    try:
        court_code, cases = load_cases(a.cases, a.court_code, a.shard)
    except ValueError as e:
        log(str(e))
        return 4
    if not court_code or not cases:
        log("no cases for this court/shard")
        return 4

    wd = os.path.abspath(a.work_dir)
    os.makedirs(wd, exist_ok=True)
    tag = "%s_%s" % (a.date, court_code) + (("_%s" % a.shard) if a.shard else "")
    progress_path = os.path.join(wd, "progress_%s.json" % tag)
    result_path = os.path.join(wd, "docs_delta_%s.json" % tag)
    reqlog_path = os.path.join(wd, "requests_%s.jsonl" % tag)
    state_path = os.path.join(wd, "worker_state.json")
    local_state_path = os.path.join(wd, "docs_state_%s.json" % court_code)

    progress = read_json(progress_path, {}) or {}
    done = set(progress.get("checked_case_keys") or [])
    failed = dict(progress.get("failed") or {})
    pending = [c for c in cases if c["case_key"] not in done and c["case_key"] not in failed]
    if a.limit > 0:
        pending = pending[:a.limit]

    ip = public_ip()
    lock_dirs = a.lock_dir if a.lock_dir is not None else default_lock_dirs()
    out_dirs = a.collector_out if a.collector_out is not None else (["C:\\BIDGUARD\\collector_out"] if os.name == "nt" else [])
    checks = {"checked_at": now_str(), "host": socket.gethostname(), "public_ip": ip}
    refusals = []
    coll = check_local_collector(os.getpid())
    checks["collector_processes"] = coll
    if coll:
        refusals.append("existing court collector process on this PC")
    lr, seen = check_ip_locks(ip, lock_dirs)
    checks["ip_lock_dirs_seen"] = seen
    checks["ip_lock"] = lr
    refusals += lr
    bw = check_block_wait(out_dirs)
    checks["block_wait"] = bw
    refusals += bw
    ws = read_json(state_path, {}) or {}
    if time.time() < float(ws.get("blocked_until") or 0):
        refusals.append("worker blocked earlier: %s" % ws.get("block_reason"))
    checks["refusals"] = refusals
    write_json(os.path.join(wd, "precheck_%s.json" % tag), checks)

    summary = {"version": VERSION, "date": a.date, "court_code": court_code, "shard": a.shard,
               "host": socket.gethostname(), "public_ip": ip, "assigned_cases": len(cases),
               "already_done": len([c for c in cases if c["case_key"] in done]), "pending_this_run": len(pending)}
    if a.dry_run or a.check_only:
        summary["precheck"] = checks
        summary["would_refuse"] = bool(refusals)
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 2 if refusals else 0
    if refusals:
        summary["status"] = "NOT_STARTED"
        summary["refusals"] = refusals
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 2

    lock = FileLock(os.path.join(wd, "docs_delta_worker.lock"))
    if not lock.acquire():
        summary["status"] = "NOT_STARTED"
        summary["refusals"] = ["another docs_delta_worker holds the lock"]
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 2

    deadline = None
    if a.deadline:
        hh, mm = [int(x) for x in a.deadline.split(":")]
        deadline = now().replace(hour=hh, minute=mm, second=0, microsecond=0)

    baseline = (read_json(a.baseline, {}) if a.baseline else {}) or {}
    local_state = read_json(local_state_path, {}) or {}
    results = read_json(result_path, {}) or {}
    deltas = results.get("deltas") or []
    client = Client(state_path, reqlog_path, court_code, allow_rest=not a.no_rest, deadline=deadline)
    status, stop_reason, rc, checked = "DONE", None, 0, 0
    started = now_str()
    try:
        # 준비용 첫 화면 GET 은 하지 않는다. s5/court_client.py 와 같이 사건 POST 부터 시작한다.
        # (v0.1.0 의 GET /pgj/index.on 은 13:02 KST 리치빌 1호에서 HTTP 500)
        for c in pending:
            if a.max_requests and client.requests >= a.max_requests:
                status, stop_reason = "PARTIAL", "max_requests"
                break
            ck = c["case_key"]
            try:
                docs, serv = parse_dlvr(client.post(DLVR, {"dma_srchDlvrOfdocDts": {
                    "cortOfcCd": c["court_code"], "csNo": c["sa_no"], "srchFlag": "F"}}, "dlvr_%s" % ck))
                dx = []
                if not a.no_dxdy:
                    dx = parse_dxdy(client.post(DXDY, {"dma_srchDxdyDtsLst": {
                        "cortOfcCd": c["court_code"], "csNo": c["sa_no"]}}, "dxdy_%s" % ck))
            except (Blocked, Stopped):
                raise
            except Exception as e:
                failed[ck] = ("%s: %s" % (type(e).__name__, e))[:200]
                write_json(progress_path, {"date": a.date, "court_code": court_code, "updated_at": now_str(),
                                           "checked_case_keys": sorted(done), "failed": failed})
                continue
            curr = {"documents": docs, "services": serv, "dxdy": dx}
            h = sig(curr)
            prev = local_state.get(ck) or baseline.get(ck)
            rec = dict(c)
            rec["checked_at"] = now_str()
            if prev is None:
                rec.update({"change_kind": "INITIAL_SNAPSHOT", "documents_count": len(docs),
                            "services_count": len(serv), "dxdy_count": len(dx),
                            "alert_keywords": alert_hits(docs[-5:] + dx[-3:]),
                            "latest_documents": docs[-3:], "latest_services": serv[-3:], "latest_dxdy": dx[-2:]})
            elif prev.get("hash") == h:
                rec.update({"change_kind": "UNCHANGED"})
            else:
                nd = diff_list(prev.get("documents"), docs)
                ns = diff_list(prev.get("services"), serv)
                nx = diff_list(prev.get("dxdy"), dx)
                rec.update({"change_kind": "CHANGED", "new_documents": nd, "new_services": ns, "new_dxdy": nx,
                            "alert_keywords": alert_hits(nd + ns + nx)})
            deltas = [d for d in deltas if d.get("case_key") != ck] + [rec]
            st = {"hash": h, "updated_at": now_str()}
            st.update(curr)
            local_state[ck] = st
            done.add(ck)
            checked += 1
            write_json(local_state_path, local_state)
            write_json(progress_path, {"date": a.date, "court_code": court_code, "updated_at": now_str(),
                                       "checked_case_keys": sorted(done), "failed": failed})
            write_json(result_path, {"date": a.date, "court_code": court_code, "shard": a.shard,
                                     "host": socket.gethostname(), "public_ip": ip, "updated_at": now_str(),
                                     "deltas": deltas})
    except Blocked as e:
        status, stop_reason, rc = "BLOCKED", str(e), 3
    except Stopped as e:
        status, stop_reason = "PARTIAL", str(e)
    finally:
        lock.release()

    remaining = [c["case_key"] for c in cases if c["case_key"] not in done and c["case_key"] not in failed]
    if remaining and status == "DONE":
        status = "PARTIAL"
    kinds = {}
    for d in deltas:
        kinds[d.get("change_kind")] = kinds.get(d.get("change_kind"), 0) + 1
    summary.update({"status": status, "stop_reason": stop_reason, "started_at": started, "ended_at": now_str(),
                    "checked_this_run": checked,
                    "checked_total": len([c for c in cases if c["case_key"] in done]),
                    "failed": failed, "remaining": len(remaining), "requests_this_run": client.requests,
                    "daily_count": client.daily(), "change_kinds": kinds,
                    "result_json": result_path, "request_log": reqlog_path, "progress": progress_path})
    write_json(os.path.join(wd, "status_%s.json" % tag), summary)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
