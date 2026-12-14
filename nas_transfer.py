"""Controller-owned NAS transfer policy and receipt ledger.

The collector receives a durable policy from the controller and must cache it
locally. That lets its NAS copy loop continue while the controller is offline;
the collector later replays its transfer journal to this idempotent API.
"""
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path, PurePosixPath

SHA = re.compile(r"^[a-f0-9]{64}$")
EVENT = re.compile(r"^[A-Za-z0-9_.:-]{8,120}$")
POLICY_MODES = {"NAS_DIRECT_WITH_LOCAL_SPOOL"}


def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS collector_storage_policies (
      collector TEXT PRIMARY KEY,
      mode TEXT NOT NULL,
      windows_target TEXT NOT NULL,
      nas_relative_root TEXT NOT NULL,
      local_source_root TEXT NOT NULL DEFAULT '',
      check_interval_seconds INTEGER NOT NULL DEFAULT 60,
      preserve_source INTEGER NOT NULL DEFAULT 1,
      hash_algorithm TEXT NOT NULL DEFAULT 'SHA-256',
      atomic_suffix TEXT NOT NULL DEFAULT '.part',
      controller_offline_queue INTEGER NOT NULL DEFAULT 1,
      updated_at INTEGER NOT NULL,
      updated_by TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS nas_transfer_receipts (
      collector TEXT NOT NULL,
      event_id TEXT NOT NULL,
      reported_at INTEGER NOT NULL,
      case_no TEXT NOT NULL DEFAULT '',
      item_no TEXT NOT NULL DEFAULT '',
      doc_type TEXT NOT NULL DEFAULT '',
      file_name TEXT NOT NULL,
      nas_relative_path TEXT NOT NULL,
      sha256 TEXT NOT NULL,
      size_bytes INTEGER NOT NULL,
      status TEXT NOT NULL,
      verified_at INTEGER,
      detail TEXT NOT NULL DEFAULT '',
      payload_sha256 TEXT NOT NULL,
      PRIMARY KEY(collector,event_id));
    CREATE INDEX IF NOT EXISTS nas_transfer_recent_idx
      ON nas_transfer_receipts(reported_at DESC);
    CREATE INDEX IF NOT EXISTS nas_transfer_hash_idx
      ON nas_transfer_receipts(sha256);
    """)
    columns = {r["name"] for r in con.execute("PRAGMA table_info(collector_storage_policies)").fetchall()}
    if "local_source_root" not in columns:
        con.execute("ALTER TABLE collector_storage_policies ADD COLUMN local_source_root TEXT NOT NULL DEFAULT ''")


def _safe_rel(value):
    raw = str(value or "").replace("\\", "/").strip()
    p = PurePosixPath(raw)
    if not raw or p.is_absolute() or any(x in ("", ".", "..") for x in p.parts):
        raise ValueError("nas_relative_path must stay inside the NAS root")
    if any(ord(ch) < 32 for ch in raw) or len(raw) > 500:
        raise ValueError("invalid nas_relative_path")
    return p.as_posix()


def _safe_file(value):
    name = str(value or "").strip()
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or any(ord(ch) < 32 for ch in name) or len(name) > 180):
        raise ValueError("file_name must be a basename")
    return name


def _policy(row):
    if not row:
        return None
    return {
        "mode": row["mode"],
        "windows_target": row["windows_target"],
        "nas_relative_root": row["nas_relative_root"],
        "local_source_root": row["local_source_root"],
        "check_interval_seconds": row["check_interval_seconds"],
        "preserve_source": bool(row["preserve_source"]),
        "hash_algorithm": row["hash_algorithm"],
        "atomic_suffix": row["atomic_suffix"],
        "controller_offline_queue": bool(row["controller_offline_queue"]),
        "updated_at": row["updated_at"],
    }


def policy_for(con, collector):
    row = con.execute("SELECT * FROM collector_storage_policies WHERE collector=?",
                      (collector,)).fetchone()
    return _policy(row)


def set_policy(con, body, who="manager"):
    name = str(body.get("collector") or "").strip()
    mode = str(body.get("mode") or "NAS_DIRECT_WITH_LOCAL_SPOOL").upper()
    target = str(body.get("windows_target") or "").strip()
    source = str(body.get("local_source_root") or "").strip()
    relroot = _safe_rel(body.get("nas_relative_root"))
    if not name or len(name) > 60:
        raise ValueError("registered collector name required")
    if not con.execute("SELECT 1 FROM collectors WHERE name=?", (name,)).fetchone():
        raise ValueError("collector must be registered")
    if mode not in POLICY_MODES:
        raise ValueError("unsupported storage policy")
    if not target or len(target) > 500 or any(ord(ch) < 32 for ch in target):
        raise ValueError("Windows NAS target required")
    windows_absolute = len(source) > 2 and source[1] == ":" and source[2] in (chr(92), "/")
    unc_absolute = source.startswith(chr(92) * 2)
    if (not source or len(source) > 500 or any(ord(ch) < 32 for ch in source)
            or not (source.startswith("/") or windows_absolute or unc_absolute)):
        raise ValueError("absolute local source path required")
    now = int(time.time())
    con.execute("""INSERT INTO collector_storage_policies
      (collector,mode,windows_target,local_source_root,nas_relative_root,check_interval_seconds,
       preserve_source,hash_algorithm,atomic_suffix,controller_offline_queue,updated_at,updated_by)
      VALUES(?,?,?,?,?,60,1,'SHA-256','.part',1,?,?)
      ON CONFLICT(collector) DO UPDATE SET mode=excluded.mode,
       windows_target=excluded.windows_target,local_source_root=excluded.local_source_root,
       nas_relative_root=excluded.nas_relative_root,
       check_interval_seconds=60,preserve_source=1,hash_algorithm='SHA-256',
       atomic_suffix='.part',controller_offline_queue=1,updated_at=excluded.updated_at,
       updated_by=excluded.updated_by""",
      (name, mode, target, source, relroot, now, str(who)[:60]))
    return policy_for(con, name)


def _verify_nas(root, rel, sha, size):
    root_path = Path(root)
    if not root or not root_path.is_mount():
        return False, "NAS_NOT_MOUNTED"
    base = root_path.resolve(strict=True)
    try:
        candidate = (base / rel).resolve(strict=True)
    except FileNotFoundError:
        return False, "NAS_FILE_NOT_FOUND"
    if base not in candidate.parents or not candidate.is_file():
        return False, "NAS_FILE_NOT_FOUND_OR_OUTSIDE_ROOT"
    h = hashlib.sha256()
    total = 0
    with candidate.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
            total += len(chunk)
    if total != size or not hmac.compare_digest(h.hexdigest(), sha):
        return False, "NAS_SHA256_OR_SIZE_MISMATCH"
    return True, ""


def receive(con, name, body):
    event_id = str(body.get("event_id") or "").strip()
    if not EVENT.fullmatch(event_id):
        raise ValueError("stable event_id required")
    file_name = _safe_file(body.get("file_name"))
    rel = _safe_rel(body.get("nas_relative_path"))
    policy = policy_for(con, name)
    if not policy:
        raise ValueError("NAS storage policy has not been assigned by the controller")
    root = policy["nas_relative_root"].rstrip("/")
    if rel != root and not rel.startswith(root + "/"):
        raise ValueError("nas_relative_path is outside this collector's assigned NAS directory")
    sha = str(body.get("sha256") or "").lower()
    size = body.get("size_bytes")
    if not SHA.fullmatch(sha) or type(size) is not int or size <= 0:
        raise ValueError("sha256 and positive size_bytes required")
    status = str(body.get("status") or "COPIED").upper()
    if status not in ("COPIED", "WAITING", "FAILED"):
        raise ValueError("status must be COPIED, WAITING, or FAILED")
    case_no = str(body.get("case_no") or "")[:90]
    item_no = str(body.get("item_no") or "")[:40]
    doc_type = str(body.get("doc_type") or "")[:40]
    detail = " ".join(str(body.get("detail") or "").split())[:200]
    normalized = {"collector": name, "event_id": event_id, "case_no": case_no,
                  "item_no": item_no, "doc_type": doc_type, "file_name": file_name,
                  "nas_relative_path": rel, "sha256": sha, "size_bytes": size,
                  "status": status, "detail": detail}
    digest = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")).encode()).hexdigest()
    duplicate_hash = con.execute("SELECT 1 FROM nas_transfer_receipts WHERE sha256=? LIMIT 1",
                                (sha,)).fetchone() is not None
    old = con.execute("SELECT payload_sha256,status FROM nas_transfer_receipts "
                      "WHERE collector=? AND event_id=?", (name, event_id)).fetchone()
    if old:
        if not hmac.compare_digest(old["payload_sha256"], digest):
            raise FileExistsError("event_id reused with different transfer content")
        return {"status": "DUPLICATE_DELIVERY", "event_id": event_id,
                "recorded_status": old["status"]}
    verified_at = None
    final_status = status
    if status == "COPIED":
        ok, why = _verify_nas(os.environ.get("BIDGUARD_NAS_ROOT", ""), rel, sha, size)
        if ok:
            final_status = "VERIFIED"
            verified_at = int(time.time())
        else:
            final_status = "REPORTED"
            detail = (detail + " " + why).strip()[:200]
    con.execute("""INSERT INTO nas_transfer_receipts
      (collector,event_id,reported_at,case_no,item_no,doc_type,file_name,nas_relative_path,
       sha256,size_bytes,status,verified_at,detail,payload_sha256)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (name, event_id, int(time.time()), case_no, item_no, doc_type, file_name,
       rel, sha, size, final_status, verified_at, detail, digest))
    return {"status": final_status, "event_id": event_id,
            "verified": final_status == "VERIFIED", "duplicate_hash": duplicate_hash}


def verify_pending(con, limit=100):
    rows = con.execute("""SELECT collector,event_id,nas_relative_path,sha256,size_bytes
      FROM nas_transfer_receipts WHERE status='REPORTED' ORDER BY reported_at LIMIT ?""",
      (limit,)).fetchall()
    out = {"checked": 0, "verified": 0, "failed": 0}
    root = os.environ.get("BIDGUARD_NAS_ROOT", "")
    for row in rows:
        ok, why = _verify_nas(root, row["nas_relative_path"], row["sha256"], row["size_bytes"])
        out["checked"] += 1
        if ok:
            con.execute("""UPDATE nas_transfer_receipts SET status='VERIFIED',verified_at=?,detail=''
              WHERE collector=? AND event_id=?""", (int(time.time()), row["collector"], row["event_id"]))
            out["verified"] += 1
        elif why != "NAS_NOT_MOUNTED":
            con.execute("""UPDATE nas_transfer_receipts SET status='FAILED',detail=?
              WHERE collector=? AND event_id=?""", (why, row["collector"], row["event_id"]))
            out["failed"] += 1
    return out


def admin_state(con):
    policies = [dict(r) for r in con.execute("""SELECT p.collector,p.mode,p.windows_target,
      p.local_source_root,p.nas_relative_root,p.check_interval_seconds,p.updated_at,p.updated_by,
      COALESCE(SUM(CASE WHEN t.status='VERIFIED' THEN 1 ELSE 0 END),0) verified_count
      FROM collector_storage_policies p LEFT JOIN nas_transfer_receipts t ON t.collector=p.collector
      GROUP BY p.collector ORDER BY p.collector""")]
    totals = {r["status"]: r["count"] for r in con.execute(
      "SELECT status,COUNT(*) count FROM nas_transfer_receipts GROUP BY status")}
    rows = [dict(r) for r in con.execute("""SELECT collector,event_id,reported_at,case_no,item_no,
      doc_type,file_name,nas_relative_path,sha256,size_bytes,status,verified_at,detail
      FROM nas_transfer_receipts ORDER BY reported_at DESC LIMIT 200""")]
    duplicate_hashes = con.execute("""SELECT COUNT(*) FROM
      (SELECT sha256 FROM nas_transfer_receipts GROUP BY sha256 HAVING COUNT(*)>1)""").fetchone()[0]
    return {"policies": policies, "totals": totals, "duplicate_hash_groups": duplicate_hashes,
            "receipts": rows}


def route(handler, method, path, query):
    if path not in ("/api/admin/nas-transfer", "/api/collector/nas-transfer", "/api/collector/nas-transfer/batch",
                    "/api/admin/nas-transfer/verify"):
        return False
    try:
        if path == "/api/admin/nas-transfer":
            if not handler._admin():
                handler._json(403, {"ok": False, "error": "admin auth required"})
                return True
            if method == "GET":
                with handler.db_module() as con:
                    handler._json(200, {"ok": True, **admin_state(con)})
                return True
            if method == "POST":
                body = handler._body()
                with handler.db_module() as con:
                    out = set_policy(con, body)
                handler._json(200, {"ok": True, "policy": out})
                return True
        elif path == "/api/admin/nas-transfer/verify":
            if method != "POST" or not handler._admin():
                handler._json(403 if method == "POST" else 405,
                              {"ok": False, "error": "admin auth required or method not allowed"})
                return True
            with handler.db_module() as con:
                out = verify_pending(con)
            handler._json(200, {"ok": True, **out})
            return True
        elif path in ("/api/collector/nas-transfer", "/api/collector/nas-transfer/batch"):
            if method != "POST":
                handler._json(405, {"ok": False, "error": "method not allowed"})
                return True
            body = handler._body()
            name = str(body.get("name") or "").strip()
            with handler.db_module() as con:
                if handler._collector_ok(con, name) is None:
                    handler._json(403, {"ok": False, "error": "approved collector token required"})
                    return True
                if path.endswith("/batch"):
                    items = body.get("items")
                    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
                        raise ValueError("items must contain 1..1000 transfer records")
                    results = [receive(con, name, item) for item in items if isinstance(item, dict)]
                    if len(results) != len(items):
                        raise ValueError("each transfer record must be an object")
                    out = {"accepted": len(results), "results": results}
                else:
                    out = receive(con, name, body)
            handler._json(200, {"ok": True, **out})
            return True
        handler._json(405, {"ok": False, "error": "method not allowed"})
    except FileExistsError as exc:
        handler._json(409, {"ok": False, "error": str(exc)[:160]})
        return True
    except (ValueError, TypeError, OSError) as exc:
        handler._json(400, {"ok": False, "error": str(exc)[:160]})
        return True
    return True
