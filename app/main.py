"""ZynGo API: wallet transfers on a double-entry ledger."""
import sqlite3
from decimal import Decimal
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from app import db

STATIC = Path(__file__).parent / "static"
@asynccontextmanager
async def lifespan(_app):
    db.init_db(); yield
app = FastAPI(title="ZynGo", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

class Auth(BaseModel):
    email: str = Field(min_length=5, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)
    name: str | None = Field(default=None, max_length=80)
class Transfer(BaseModel):
    receiver_email: str = Field(min_length=5, max_length=254)
    amount_rupees: Decimal = Field(gt=0, le=Decimal('1000000'), max_digits=9, decimal_places=2)
    idempotency_key: str = Field(min_length=8, max_length=128)
    note: str | None = Field(default=None, max_length=200)

def current(authorization):
    user = db.user_for_token(authorization[7:].strip()) if authorization and authorization.lower().startswith("bearer ") else None
    if user is None: raise HTTPException(401, "Login required.")
    return user

@app.get("/", include_in_schema=False)
def home(): return FileResponse(STATIC / "index.html")
@app.get("/health")
def health(): return {"status": "ok"}

@app.post("/api/auth/register", status_code=201)
def register(p: Auth):
    db.init_db()
    try: user = db.create_user(p.email, p.password, p.name)
    except sqlite3.IntegrityError: raise HTTPException(409, "Account already exists.")
    return {"token": db.create_session(user["id"]), "user": user,
            "balance_rupees": db.balance(user["id"]) / 100}

@app.post("/api/auth/login")
def login(p: Auth):
    db.init_db(); user = db.get_user_by_email(p.email)
    if user is None or not db.verify_password(p.password, user["password_hash"]):
        raise HTTPException(401, "Invalid email or password.")
    return {"token": db.create_session(user["id"]),
            "user": {"id": user["id"], "email": user["email"], "name": user["name"]}}

@app.get("/api/me")
def me(authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    return {"user": user, "balance_rupees": db.balance(user["id"]) / 100}

@app.post("/api/transfer", status_code=201)
def do_transfer(p: Transfer, authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    paise = int(p.amount_rupees * 100)
    try:
        t = db.transfer(user["id"], p.receiver_email, paise, p.idempotency_key, p.note)
    except LookupError: raise HTTPException(404, "Receiver not found. Ask them to register first.")
    except db.SelfTransfer: raise HTTPException(422, "You cannot send money to yourself.")
    except db.InsufficientFunds: raise HTTPException(422, "Insufficient balance.")
    except db.IdempotencyConflict: raise HTTPException(409, "Idempotency key already used for a different payment.")
    return {"transfer_id": t["id"], "amount_rupees": t["amount_paise"] / 100,
            "duplicate": t["duplicate"], "balance_rupees": db.balance(user["id"]) / 100}

@app.get("/api/history")
def get_history(authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    return {"balance_rupees": db.balance(user["id"]) / 100,
            "transfers": [{**t, "amount_rupees": t["amount_paise"] / 100} for t in db.history(user["id"])]}

@app.get("/api/statement")
def get_statement(authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    return {"entries": [{**e, "amount_rupees": e["amount_paise"] / 100} for e in db.statement(user["id"])]}

class MoneyRequest(BaseModel):
    payer_email: str = Field(min_length=5, max_length=254)
    amount_rupees: float = Field(gt=0, le=1_000_000)
    note: str | None = Field(default=None, max_length=200)
class Split(BaseModel):
    emails: list[str] = Field(min_length=2, max_length=20)
    total_rupees: float = Field(gt=0, le=1_000_000)
    note: str | None = Field(default=None, max_length=200)

@app.post("/api/requests", status_code=201)
def make_request(p: MoneyRequest, authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    try: rid = db.create_request(user["id"], p.payer_email, int(round(p.amount_rupees*100)), p.note)
    except LookupError: raise HTTPException(404, "Payer not found. Ask them to register first.")
    return {"request_id": rid, "status": "pending"}

@app.get("/api/requests")
def get_requests(authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    return {"requests": [{**r, "amount_rupees": r["amount_paise"]/100,
            "mine_to_pay": r["payer_email"] == user["email"]} for r in db.list_requests(user)]}

@app.post("/api/requests/{request_id}/pay")
def pay_req(request_id: int, authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization)
    try: t = db.pay_request(request_id, user)
    except LookupError: raise HTTPException(404, "Request not found.")
    except PermissionError: raise HTTPException(403, "This request is not for you.")
    except ValueError as e: raise HTTPException(422, str(e))
    except db.InsufficientFunds: raise HTTPException(422, "Insufficient balance.")
    return {"paid": True, "balance_rupees": db.balance(user["id"])/100}

@app.post("/api/split", status_code=201)
def split_bill(p: Split, authorization: str | None = Header(default=None)):
    """Split a bill: request an equal share from each friend."""
    db.init_db(); user = current(authorization)
    share = int(round(p.total_rupees*100)) // len(p.emails)
    ids = []
    for email in p.emails:
        try: ids.append(db.create_request(user["id"], email, share, p.note or "Split bill"))
        except LookupError: raise HTTPException(404, f"{email} not found. Ask them to register first.")
    return {"share_rupees": share/100, "request_ids": ids}

@app.get("/api/analytics")
def get_analytics(authorization: str | None = Header(default=None)):
    db.init_db(); user = current(authorization); a = db.analytics(user["id"])
    return {"sent_rupees": a["sent_paise"]/100, "sent_count": a["sent_count"],
            "received_rupees": a["received_paise"]/100, "received_count": a["received_count"],
            "top_receivers": [{"email": r["email"], "rupees": r["s"]/100} for r in a["top_receivers"]]}

@app.get("/api/statement.csv")
def statement_csv(authorization: str | None = Header(default=None)):
    from fastapi.responses import PlainTextResponse
    db.init_db(); user = current(authorization)
    lines = ["id,transfer_id,amount_rupees,created_at"] + [
        f"{e['id']},{e['transfer_id']},{e['amount_paise']/100},{e['created_at']}" for e in db.statement(user["id"])]
    return PlainTextResponse("\n".join(lines), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=zyngo-statement.csv"})

@app.get("/api/my-qr")
def my_qr(authorization: str | None = Header(default=None)):
    """QR code anyone can scan to pay you (encodes your ZynGo pay link)."""
    import segno
    from fastapi.responses import Response
    db.init_db(); user = current(authorization)
    qr = segno.make(f"zyngo://pay/{user['email']}", error="m")
    import io; buf = io.BytesIO(); qr.save(buf, kind="svg", scale=6, dark="#102552")
    return Response(buf.getvalue(), media_type="image/svg+xml")
