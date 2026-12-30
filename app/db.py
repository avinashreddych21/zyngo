"""ZynGo storage: double-entry ledger on SQLite.

Every transfer writes two ledger entries (debit + credit) that sum to zero,
inside one transaction, so money is never created or lost. Balances are
derived from the ledger, never stored as a mutable number.
"""
import base64, hashlib, hmac, json, os, secrets, sqlite3, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

def db_path(): return os.environ.get("ZYNGO_DB", "zyngo.db")
def _turso_config() -> tuple[str, str] | None:
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    if not url or not token:
        return None
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    return url.rstrip("/"), token


def _encode_value(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode()}
    return {"type": "text", "value": str(v)}


def _decode_value(v):
    t = v.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(v["value"])
    if t == "float":
        return float(v["value"])
    if t == "blob":
        return base64.b64decode(v["base64"])
    return v.get("value")


class _Row(dict):
    """Dict row that also supports index access, like sqlite3.Row."""
    def __init__(self, cols, values):
        super().__init__(zip(cols, values))
        self._values = list(values)
    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _Cursor:
    def __init__(self, rows, lastrowid=None):
        self._rows = rows
        self.lastrowid = lastrowid
    def fetchone(self):
        return self._rows[0] if self._rows else None
    def fetchall(self):
        return list(self._rows)
    def __iter__(self):
        return iter(self._rows)


class TursoConnection:
    """Minimal sqlite3.Connection-shaped client for Turso's HTTP API."""
    def __init__(self, url, token):
        self._url, self._token = url, token

    def _pipeline(self, statements):
        reqs = [{"type": "execute",
                 "stmt": {"sql": sql, "args": [_encode_value(a) for a in args]}}
                for sql, args in statements]
        reqs.append({"type": "close"})
        req = urllib.request.Request(
            self._url + "/v2/pipeline",
            data=json.dumps({"requests": reqs}).encode(),
            headers={"Authorization": f"Bearer {self._token}",
                     "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise sqlite3.OperationalError(f"Turso HTTP {e.code}") from e
        results = []
        for item in data.get("results", []):
            if item.get("type") == "error":
                msg = (item.get("error") or {}).get("message", "Turso error")
                if "UNIQUE constraint" in msg or "constraint failed" in msg.lower():
                    raise sqlite3.IntegrityError(msg)
                raise sqlite3.OperationalError(msg)
            if item.get("type") == "ok" and item.get("response", {}).get("type") == "execute":
                results.append(item["response"]["result"])
        return results

    def execute(self, sql, params=()):
        result = self._pipeline([(sql, tuple(params))])[0]
        cols = [c["name"] for c in result.get("cols", [])]
        rows = [_Row(cols, [_decode_value(v) for v in row])
                for row in result.get("rows", [])]
        last = result.get("last_insert_rowid")
        return _Cursor(rows, int(last) if last is not None else None)

    def executescript(self, script):
        statements = [(s.strip(), ()) for s in script.split(";") if s.strip()]
        if statements:
            self._pipeline(statements)
        return _Cursor([])

    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    def close(self):
        pass


def connect():
    cfg=_turso_config()
    if cfg: return TursoConnection(*cfg)
    c = sqlite3.connect(db_path()); c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON"); return c
def _now(): return datetime.now(timezone.utc).isoformat()

def init_db():
    p = db_path()
    if not _turso_config() and p != ":memory:": Path(p).parent.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,
          email TEXT UNIQUE NOT NULL, name TEXT, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,
          user_id INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS transfers(id INTEGER PRIMARY KEY AUTOINCREMENT,
          idempotency_key TEXT NOT NULL, sender_id INTEGER NOT NULL, receiver_id INTEGER NOT NULL,
          amount_paise INTEGER NOT NULL, note TEXT, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ledger_entries(id INTEGER PRIMARY KEY AUTOINCREMENT,
          transfer_id INTEGER NOT NULL REFERENCES transfers(id), user_id INTEGER NOT NULL,
          amount_paise INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_entries_user ON ledger_entries(user_id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_transfer_idempotency ON transfers(sender_id, idempotency_key);
        INSERT OR IGNORE INTO users(id,email,name,password_hash,created_at)
          VALUES(0,'system@zyngo.internal','ZynGo System','!disabled',datetime('now'));
        """)
        cols=[r[1] for r in c.execute("PRAGMA table_info(users)")]
        if "handle" not in cols: c.execute("ALTER TABLE users ADD COLUMN handle TEXT")
        if "pin_hash" not in cols: c.execute("ALTER TABLE users ADD COLUMN pin_hash TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_handle ON users(handle)")

def hash_password(pw):
    salt = secrets.token_bytes(16)
    return f"pbkdf2${salt.hex()}${hashlib.pbkdf2_hmac('sha256',pw.encode(),salt,200_000).hex()}"
def verify_password(pw, stored):
    try: _, s, d = stored.split("$")
    except Exception: return False
    return hmac.compare_digest(hashlib.pbkdf2_hmac('sha256',pw.encode(),bytes.fromhex(s),200_000).hex(), d)

def make_handle(email):
    base=''.join(ch for ch in email.split('@')[0].lower() if ch.isalnum() or ch in '._-') or 'user'
    handle=f"{base}@zyngo"; n=1
    while get_user_by_handle(handle): n+=1; handle=f"{base}{n}@zyngo"
    return handle
def get_user_by_handle(handle):
    h=handle.strip().lower()
    if '@' not in h: h=f"{h}@zyngo"
    with connect() as c:
        r=c.execute("SELECT * FROM users WHERE handle=?",(h,)).fetchone()
    return dict(r) if r else None
def create_user(email, password, name=None, pin=None):
    with connect() as c:
        handle = make_handle(email)
        cur = c.execute("INSERT INTO users(email,name,password_hash,created_at,handle,pin_hash) VALUES(?,?,?,?,?,?)",
                        (email.lower(), name, hash_password(password), _now(), handle,
                         hash_password(pin) if pin else None))
        uid = cur.lastrowid
    # welcome credit from system user 0-style entry via a genesis transfer
    grant(uid, 100_000, "Welcome bonus")  # Rs 1,000 in paise
    return {"id": uid, "email": email.lower(), "name": name, "handle": handle}

def grant(user_id, amount_paise, note):
    with connect() as c:
        cur = c.execute("INSERT INTO transfers(idempotency_key,sender_id,receiver_id,amount_paise,note,created_at) VALUES(?,?,?,?,?,?)",
                        (f"grant-{user_id}-{secrets.token_hex(6)}", 0, user_id, amount_paise, note, _now()))
        tid = cur.lastrowid
        c.execute("INSERT INTO ledger_entries(transfer_id,user_id,amount_paise,created_at) VALUES(?,?,?,?)",
                  (tid, 0, -amount_paise, _now()))
        c.execute("INSERT INTO ledger_entries(transfer_id,user_id,amount_paise,created_at) VALUES(?,?,?,?)",
                  (tid, user_id, amount_paise, _now()))
    return tid

def get_user_by_email(email):
    with connect() as c:
        r = c.execute("SELECT * FROM users WHERE email=?", (email.lower(),)).fetchone()
    return dict(r) if r else None

def create_session(uid):
    t = secrets.token_urlsafe(32)
    with connect() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (hashlib.sha256(t.encode()).hexdigest(), uid, _now()))
    return t

def user_for_token(t):
    if not t: return None
    with connect() as c:
        r = c.execute("SELECT u.id,u.email,u.name,u.handle FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?",
                      (hashlib.sha256(t.encode()).hexdigest(),)).fetchone()
    return dict(r) if r else None

def balance(user_id):
    with connect() as c:
        return c.execute("SELECT COALESCE(SUM(amount_paise),0) b FROM ledger_entries WHERE user_id=?",
                         (user_id,)).fetchone()["b"]

class InsufficientFunds(Exception): pass
class SelfTransfer(Exception): pass
class IdempotencyConflict(Exception): pass

def transfer(sender_id, receiver_email, amount_paise, idempotency_key, note=None):
    """Atomic double-entry transfer. Same idempotency key = same result, no double debit."""
    if amount_paise <= 0: raise ValueError("Amount must be positive")
    receiver = get_user_by_email(receiver_email.strip())
    if receiver is None: raise LookupError("Receiver not found")
    if receiver["id"] == sender_id: raise SelfTransfer()
    with connect() as c:
        if not _turso_config(): c.execute("BEGIN IMMEDIATE")
        existing = c.execute("SELECT * FROM transfers WHERE sender_id=? AND idempotency_key=?",
                             (sender_id, idempotency_key)).fetchone()
        if existing:
            if existing["receiver_id"] != receiver["id"] or existing["amount_paise"] != amount_paise:
                raise IdempotencyConflict()
            return dict(existing) | {"duplicate": True}
        bal = c.execute("SELECT COALESCE(SUM(amount_paise),0) b FROM ledger_entries WHERE user_id=?",
                        (sender_id,)).fetchone()["b"]
        if bal < amount_paise: raise InsufficientFunds()
        cur = c.execute("INSERT INTO transfers(idempotency_key,sender_id,receiver_id,amount_paise,note,created_at) VALUES(?,?,?,?,?,?)",
                        (idempotency_key, sender_id, receiver["id"], amount_paise, note, _now()))
        tid = cur.lastrowid
        c.execute("INSERT INTO ledger_entries(transfer_id,user_id,amount_paise,created_at) VALUES(?,?,?,?)",
                  (tid, sender_id, -amount_paise, _now()))
        c.execute("INSERT INTO ledger_entries(transfer_id,user_id,amount_paise,created_at) VALUES(?,?,?,?)",
                  (tid, receiver["id"], amount_paise, _now()))
        row = c.execute("SELECT * FROM transfers WHERE id=?", (tid,)).fetchone()
    return dict(row) | {"duplicate": False}

def history(user_id, limit=50):
    with connect() as c:
        rows = c.execute("""SELECT t.id,t.amount_paise,t.note,t.created_at,t.sender_id,t.receiver_id,
          s.email sender_email, r.email receiver_email
          FROM transfers t LEFT JOIN users s ON s.id=t.sender_id LEFT JOIN users r ON r.id=t.receiver_id
          WHERE t.sender_id=? OR t.receiver_id=? ORDER BY t.id DESC LIMIT ?""",
          (user_id, user_id, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r); d["direction"] = "sent" if d["sender_id"] == user_id else "received"; out.append(d)
    return out

def statement(user_id, limit=100):
    with connect() as c:
        rows = c.execute("SELECT * FROM ledger_entries WHERE user_id=? ORDER BY id DESC LIMIT ?",
                         (user_id, limit)).fetchall()
    return [dict(r) for r in rows]

def init_requests():
    with connect() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS money_requests(
          id INTEGER PRIMARY KEY AUTOINCREMENT, requester_id INTEGER NOT NULL,
          payer_email TEXT NOT NULL, amount_paise INTEGER NOT NULL, note TEXT,
          status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL)""")

def create_request(requester_id, payer_email, amount_paise, note=None):
    init_requests()
    if get_user_by_email(payer_email) is None: raise LookupError("Payer not found")
    with connect() as c:
        cur=c.execute("INSERT INTO money_requests(requester_id,payer_email,amount_paise,note,created_at) VALUES(?,?,?,?,?)",
                      (requester_id,payer_email.lower(),amount_paise,note,_now()))
        return cur.lastrowid

def list_requests(user):
    init_requests()
    with connect() as c:
        rows=c.execute("""SELECT r.*,u.email requester_email FROM money_requests r
          JOIN users u ON u.id=r.requester_id
          WHERE r.requester_id=? OR r.payer_email=? ORDER BY r.id DESC LIMIT 50""",
          (user["id"],user["email"])).fetchall()
    return [dict(r) for r in rows]

def pay_request(request_id, payer):
    init_requests()
    with connect() as c:
        r=c.execute("SELECT * FROM money_requests WHERE id=?",(request_id,)).fetchone()
    if r is None: raise LookupError("Request not found")
    if r["payer_email"]!=payer["email"]: raise PermissionError("Not your request")
    if r["status"]!="pending": raise ValueError("Request already settled")
    with connect() as c:
        req=c.execute("SELECT email FROM users WHERE id=?",(r["requester_id"],)).fetchone()
    t=transfer(payer["id"],req["email"],r["amount_paise"],f"request-{request_id}",r["note"] or "Money request")
    with connect() as c:
        c.execute("UPDATE money_requests SET status='paid' WHERE id=?",(request_id,))
    return t

def analytics(user_id):
    with connect() as c:
        sent=c.execute("SELECT COALESCE(SUM(amount_paise),0) s,COUNT(*) n FROM transfers WHERE sender_id=?",(user_id,)).fetchone()
        recv=c.execute("SELECT COALESCE(SUM(amount_paise),0) s,COUNT(*) n FROM transfers WHERE receiver_id=?",(user_id,)).fetchone()
        top=c.execute("""SELECT u.email,SUM(t.amount_paise) s FROM transfers t JOIN users u ON u.id=t.receiver_id
          WHERE t.sender_id=? GROUP BY u.email ORDER BY s DESC LIMIT 5""",(user_id,)).fetchall()
    return {"sent_paise":sent["s"],"sent_count":sent["n"],"received_paise":recv["s"],
            "received_count":recv["n"],"top_receivers":[dict(r) for r in top]}
