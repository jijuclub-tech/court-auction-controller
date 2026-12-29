#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared single-IP locked HTTP client for courtauction.go.kr.

Follows BIDGUARD operating rules (/workspace/bidguard-shared/ops/court_site_operating_rules_20261229.md):
- Single process lock per public IP via /workspace/bidguard-shared/court/court_bots/court_site.lock
- Shared daily/session budget state in /workspace/bidguard-shared/ops/court_schedule_operating_state.json
- Random request interval: 8.0 ~ 12.0 seconds
- Court-to-court gap (한영님 2026-12-29 11:55 KST): if a request targets a court different from the
  previous court-specific request, wait 120 ~ 180 seconds. The previous court is kept in the shared
  state file, so the gap holds across stages (s2/s4/s5) and processes. Nationwide requests
  (empty court code, e.g. s1 list) are not a court move: 8 ~ 12 seconds, and they do not change
  the stored previous court.
- Session cap: 120 pages or 16 minutes -> 10 minute rest
- Daily cap: 360 pages/day
- Immediate stop + 180 minute cooldown on HTTP 403/429, ipcheck=false, captcha, or block text
- No bypass, no repeated retry of failed items
"""
import datetime
import fcntl
import http.cookiejar
import json
import os
import random
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

BASE = "https://www.courtauction.go.kr"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
KST = datetime.timezone(datetime.timedelta(hours=9))

STATE_PATH = "/workspace/bidguard-shared/ops/court_schedule_operating_state.json"
LOCK_PATH = "/workspace/bidguard-shared/court/court_bots/court_site.lock"

SESSION_MAX_PAGES = 120
SESSION_MAX_SEC = 16 * 60
REST_SEC = 10 * 60
DAILY_MAX_PAGES = 360
BLOCK_COOLDOWN_SEC = 180 * 60
ERROR_COOLDOWN_SEC = 30 * 60
COURT_GAP_MIN = 120.0
COURT_GAP_MAX = 180.0
NATIONWIDE = "NATIONWIDE"
REQUEST_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs", "court_request_log.jsonl")

BLOCK_WORDS = (
    "비정상적인 접속",
    "비정상적인 접근",
    "보안정책에 의하여 차단",
    "차단되었습니다",
    "접근이 제한",
    "접근이 차단",
    "로봇이 아닙니다",
    "recaptcha",
    "captcha",
    "자동입력 방지",
    "자동입력방지",
    "court_challenge",
    "로봇차단",
)

FORBIDDEN_PATHS = (
    "insertDspslGdsSpecArtcWdrwInf.on",
    "insertItrtCs.on",
    "saveBmrkSrchCond.on",
    "deleteBmrkSrchCond.on",
    "kapanet.or.kr",
)


def now_kst() -> datetime.datetime:
    return datetime.datetime.now(KST)


def now_kst_str() -> str:
    return now_kst().strftime("%Y-%m-%d %H:%M:%S KST")


def today_kst() -> str:
    return now_kst().strftime("%Y-%m-%d")


def fmt_ts(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d %H:%M:%S KST")


def extract_court_code(payload) -> str:
    """Find a court code (cortOfcCd / boCd) anywhere in a request payload. Empty -> nationwide."""
    found = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("cortOfcCd", "boCd", "cortCd") and isinstance(v, str) and v.strip():
                    found.append(v.strip())
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(payload)
    return found[0] if found else ""


def morning_collection_paused(now: datetime.datetime = None) -> bool:
    """07:45~08:00 KST: 법원 조회를 멈추고 확보한 것만 반영하는 구간 (한영님 11:44/11:55)."""
    now = now or now_kst()
    m = now.hour * 60 + now.minute
    return (7 * 60 + 45) <= m < (8 * 60)


def morning_new_court_closed(now: datetime.datetime = None) -> bool:
    """07:40~08:00 KST: 새 법원 조회를 시작하지 않는다. 이미 조회 중인 법원은 07:45까지 이어서 조회한다."""
    now = now or now_kst()
    m = now.hour * 60 + now.minute
    return (7 * 60 + 40) <= m < (8 * 60)


def trust_removed() -> bool:
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pipeline_config.json")
    try:
        with open(p, encoding="utf-8") as f:
            return bool(json.load(f).get("trust_removed", False))
    except Exception:
        return False


class CourtStopError(Exception):
    """Raised when operating rules require immediate stop (budget, cooldown, lock)."""


class CourtBlockedError(CourtStopError):
    """Raised when 403/429/ipcheck=false/block text is detected."""


class CourtSiteClient:
    """Sequential, lock-protected courtauction.go.kr JSON POST client."""

    def __init__(
        self,
        range_tag: str = "morning_pipeline",
        gap_min: float = 8.0,
        gap_max: float = 12.0,
        allow_rest: bool = True,
        dry_run: bool = False,
        state_path: str = STATE_PATH,
        lock_path: str = LOCK_PATH,
        request_log_path: str = REQUEST_LOG_PATH,
        enforce_morning_pause: bool = True,
    ):
        self.range_tag = range_tag
        self.gap_min = max(8.0, float(gap_min))
        self.gap_max = max(self.gap_min, float(gap_max))
        self.allow_rest = allow_rest
        self.dry_run = dry_run
        self.state_path = state_path
        self.lock_path = lock_path
        self.request_log_path = request_log_path
        self.enforce_morning_pause = enforce_morning_pause
        self.court_switches = 0
        self._lock_fh = None
        self._opener = None
        self._state = {}
        self.requests_made = 0
        self.errors = []

    def __enter__(self):
        if self.dry_run:
            return self
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)
        self._lock_fh = open(self.lock_path, "w", encoding="utf-8")
        try:
            fcntl.flock(self._lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock_fh.close()
            self._lock_fh = None
            raise CourtStopError(f"Another process holds IP lock: {self.lock_path}")
        self._load_state()
        self._new_session()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._lock_fh is not None:
            try:
                fcntl.flock(self._lock_fh, fcntl.LOCK_UN)
                self._lock_fh.close()
            except OSError:
                pass
            self._lock_fh = None

    def _new_session(self):
        ctx = ssl.create_default_context()
        ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0x80000000)
        cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cj),
            urllib.request.HTTPSHandler(context=ctx),
        )

    def _load_state(self):
        if os.path.exists(self.state_path):
            with open(self.state_path, encoding="utf-8") as f:
                self._state = json.load(f)
        else:
            self._state = {
                "daily": {},
                "session_start": None,
                "session_pages": 0,
                "last_end": 0,
                "last_delay": 0,
                "last_range": None,
                "rest_until": 0,
                "blocked_until": 0,
                "error_until": 0,
                "conn_errors": [],
            }

    def _save_state(self):
        if self.dry_run:
            return
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._state, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_path)

    def daily_count(self) -> int:
        return int(self._state.get("daily", {}).get(today_kst(), 0))

    def remaining_daily_budget(self) -> int:
        return max(0, DAILY_MAX_PAGES - self.daily_count())

    def _check_cooldowns(self):
        t = time.time()
        if t < self._state.get("blocked_until", 0):
            raise CourtBlockedError(
                f"block cooldown active until {fmt_ts(self._state['blocked_until'])}: "
                f"{self._state.get('block_reason', '')}"
            )
        if t < self._state.get("error_until", 0):
            raise CourtStopError(
                f"error cooldown active until {fmt_ts(self._state['error_until'])}"
            )

    def _mark_blocked(self, reason: str):
        t = time.time()
        self._state["blocked_until"] = t + BLOCK_COOLDOWN_SEC
        self._state["block_reason"] = reason
        self._state["blocked_at"] = fmt_ts(t)
        self._save_state()
        raise CourtBlockedError(f"{reason}; cooldown until {fmt_ts(self._state['blocked_until'])}")

    def _check_text_and_json(self, text: str, stage: str) -> dict:
        low = (text or "").lower()
        for w in BLOCK_WORDS:
            if w.lower() in low:
                self._mark_blocked(f"{stage}: detected block keyword '{w}'")
        if re.search(r"""["']?ipcheck["']?s*[:=]s*["']?false""", low):
            self._mark_blocked(f"{stage}: ipcheck=false")
        js = json.loads(text)
        if isinstance(js, dict):
            d = js.get("data")
            if js.get("ipcheck") is False or (isinstance(d, dict) and d.get("ipcheck") is False):
                self._mark_blocked(f"{stage}: ipcheck=false in JSON")
        return js

    def _maybe_rest(self):
        t = time.time()
        last_end = self._state.get("last_end", 0) or 0
        if self._state.get("session_start") is not None and last_end and (t - last_end >= REST_SEC):
            self._state["session_start"] = None
            self._state["session_pages"] = 0
            self._state["rest_until"] = 0
            self._new_session()
            self._save_state()

        need_rest = None
        if self._state.get("session_pages", 0) >= SESSION_MAX_PAGES:
            need_rest = f"session page limit ({SESSION_MAX_PAGES})"
        elif self._state.get("session_start") is not None and (t - self._state["session_start"] >= SESSION_MAX_SEC - 10):
            need_rest = "session time limit (16 min)"

        if need_rest:
            if not self.allow_rest:
                raise CourtStopError(f"session rest required ({need_rest}) and allow_rest=False")
            self._state["rest_until"] = t + REST_SEC
            self._save_state()
            while time.time() < self._state["rest_until"]:
                time.sleep(min(30.0, max(0.1, self._state["rest_until"] - time.time())))
            self._state["session_start"] = None
            self._state["session_pages"] = 0
            self._state["rest_until"] = 0
            self._new_session()
            self._save_state()

    def _log_request(self, rec: dict):
        if not self.request_log_path:
            return
        try:
            os.makedirs(os.path.dirname(self.request_log_path), exist_ok=True)
            with open(self.request_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def post_json(self, path: str, payload: dict, referer: str = None, stage: str = "api",
                  court_code: str = None, nationwide: bool = False) -> dict:
        for f in FORBIDDEN_PATHS:
            if f in path:
                raise PermissionError(f"Forbidden endpoint: {f}")
        if self.dry_run:
            return {"status": 200, "data": {}, "dry_run": True}

        self._check_cooldowns()
        if self.enforce_morning_pause and morning_new_court_closed() and not morning_collection_paused():
            if nationwide:
                _nc = ""
            elif court_code:
                _nc = str(court_code).strip()
            else:
                _nc = extract_court_code(payload)
            _prev = self._state.get("last_court_code") or ""
            # 법원별 요청이 직전 법원과 다른 법원이면 '새 법원'으로 보고 시작하지 않는다.
            # 전국 조회(s1)는 법원 이동이 아니므로 07:45 중단 규칙만 적용한다.
            if _nc and _nc != _prev:
                raise CourtStopError("07:40 KST 이후 새 법원 조회 시작 금지: 남은 법원은 미확인으로 두고 08:00 이후 이어받는다")
        if self.enforce_morning_pause and morning_collection_paused():
            raise CourtStopError("morning publish window 07:45-08:00 KST: court requests paused; unfinished courts stay 미확인")
        if self.daily_count() >= DAILY_MAX_PAGES:
            raise CourtStopError(f"Daily budget reached: {self.daily_count()}/{DAILY_MAX_PAGES}")
        self._maybe_rest()

        if nationwide:
            this_court = ""
        elif court_code:
            this_court = str(court_code).strip()
        else:
            this_court = extract_court_code(payload)
        scope = "court" if this_court else "nationwide"
        prev_court = self._state.get("last_court_code") or ""
        prev_end = self._state.get("last_end", 0) or 0

        last_end = prev_end
        last_delay = self._state.get("last_delay", 0) or 0
        court_switch = bool(this_court and prev_court and this_court != prev_court)
        required_gap = float(last_delay)
        if court_switch:
            required_gap = max(required_gap, random.uniform(COURT_GAP_MIN, COURT_GAP_MAX))
            self.court_switches += 1
        wait = (last_end + required_gap) - time.time()
        waited = 0.0
        if wait > 0:
            w0 = time.time()
            time.sleep(wait)
            waited = time.time() - w0

        t0 = time.time()
        self._pending_log = {
            "started_at": fmt_ts(t0),
            "stage": stage,
            "range": self.range_tag,
            "scope": scope,
            "court_code": this_court or None,
            "prev_court_code": prev_court or None,
            "court_switch": court_switch,
            "prev_end_at": fmt_ts(prev_end) if prev_end else None,
            "gap_from_prev_end_sec": round(t0 - prev_end, 2) if prev_end else None,
            "required_gap_sec": round(required_gap, 2),
            "slept_sec": round(waited, 2),
            "pid": os.getpid(),
        }
        if this_court:
            self._state["last_court_code"] = this_court
            self._state["last_court_at"] = fmt_ts(t0)
        if self._state.get("session_start") is None:
            self._state["session_start"] = t0
        self._state["last_range"] = self.range_tag
        day = today_kst()
        self._state.setdefault("daily", {})[day] = int(self._state.get("daily", {}).get(day, 0)) + 1
        self._state["session_pages"] = int(self._state.get("session_pages", 0)) + 1
        self._save_state()

        url = path if path.startswith("http") else BASE + path
        headers = {
            "User-Agent": UA,
            "Accept": "application/json",
            "Content-Type": "application/json; charset=UTF-8",
            "Origin": BASE,
            "Referer": referer or (BASE + "/pgj/index.on"),
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with self._opener.open(req, timeout=30) as resp:
                status = resp.status
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                self._mark_blocked(f"{stage}: HTTP {e.code}")
            self._state["last_end"] = time.time()
            self._state["last_delay"] = random.uniform(self.gap_min, self.gap_max)
            self._save_state()
            self.errors.append(f"{stage}: HTTP {e.code}")
            raise
        except Exception as e:
            self._state["last_end"] = time.time()
            self._state["last_delay"] = random.uniform(self.gap_min, self.gap_max)
            self._save_state()
            self.errors.append(f"{stage}: {e}")
            raise

        self.requests_made += 1
        self._state["last_end"] = time.time()
        self._state["last_delay"] = random.uniform(self.gap_min, self.gap_max)
        self._save_state()
        rec = dict(getattr(self, "_pending_log", {}) or {})
        rec.update({"http_status": status, "daily_count": self.daily_count()})
        self._log_request(rec)

        if status in (403, 429):
            self._mark_blocked(f"{stage}: HTTP {status}")
        return self._check_text_and_json(text, stage)
