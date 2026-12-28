"""Pico 2 registration metadata. A USB serial is an identifier, never a credential."""
import re

SCHEMA = """CREATE TABLE IF NOT EXISTS pico_links(
    number INTEGER PRIMARY KEY CHECK(number BETWEEN 1 AND 100),
    uid TEXT UNIQUE NOT NULL, name TEXT UNIQUE NOT NULL,
    created TEXT DEFAULT CURRENT_TIMESTAMP)"""
NUMBER = re.compile(r"(?:collector[-_]?|col-node-|수집기[-_]?)?0*([1-9][0-9]?|100)호?", re.I)
# '#' cannot occur in a wallet account. Older setup clients echo this opaque label.
LABEL = re.compile(r"#(00[1-9]|0[1-9][0-9]|100)")


def init(con):
    con.execute(SCHEMA)


def serial(value):
    if not isinstance(value, str) or not re.fullmatch("[a-fA-F0-9]{16}", value) or len(set(value.upper())) == 1:
        raise ValueError("invalid Pico serial")
    return value.upper()


def number(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("invalid collector number")
    return value


def accounts(con):
    result = {}
    for name, status in con.execute("SELECT name,status FROM collectors"):
        match = NUMBER.fullmatch(name)
        if match:
            result.setdefault(int(match[1]), []).append((name, status))
    return result


def resolve(con, n):
    entries = accounts(con).get(number(n), [])
    if len(entries) == 1 and entries[0][1] == "approved":
        return entries[0][0]
    return None


def slots(con, uid=None, admin=False):
    names = accounts(con)
    links = {n: (u.upper(), a) for n, u, a in con.execute("SELECT number,uid,name FROM pico_links")}
    current = 0
    rows = []
    for n in range(1, 101):
        entries = names.get(n, [])
        state = "free"
        if entries:
            state = "ready" if len(entries) == 1 and entries[0][1] == "approved" else "blocked"
        if n in links:
            linked, owner = links[n]
            if linked == uid:
                current = n
            if state != "ready" or owner != entries[0][0]:
                state = "blocked"
            else:
                state = "mine" if linked == uid else "used"
        row = {"number": n, "state": state, "name": "#%03d" % n}
        if admin:
            row["accounts"] = [a for a, _ in entries]
            row["linked"] = n in links
        rows.append(row)
    return {"ok": True, "slots": rows, "current": current}


def bind(con, body, authenticate, audit):
    uid, n = serial(body.get("uid")), number(body.get("number"))
    con.execute("BEGIN IMMEDIATE")
    name = resolve(con, n)
    label = "#%03d" % n
    if not name or body.get("name", name) not in (name, label) or authenticate(con, name) is None:
        return 403, {"ok": False, "error": "collector approval and key required"}
    collisions = con.execute("SELECT number,upper(uid),name FROM pico_links "
                             "WHERE number=? OR upper(uid)=? OR name=?", (n, uid, name)).fetchall()
    if collisions and (len(collisions) != 1 or tuple(collisions[0]) != (n, uid, name)):
        return 409, {"ok": False, "error": "Pico or number already registered"}
    if not collisions:
        con.execute("INSERT INTO pico_links(number,uid,name) VALUES(?,?,?)", (n, uid, name))
        audit(con, name, "Pico 2 linked #%d" % n)
    return 200, {"ok": True, "number": n, "name": body.get("name", name), "uid": uid,
                 "registered": True, "existing": bool(collisions)}
