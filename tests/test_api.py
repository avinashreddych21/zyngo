import os, tempfile
os.environ["ZYNGO_DB"] = tempfile.mktemp(suffix=".db")
from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)

def reg(email):
    r = client.post("/api/auth/register", json={"email": email, "password": "password123"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}

def test_transfer_flow_and_idempotency():
    a, b = reg("a@pay.test"), reg("b@pay.test")
    assert client.get("/api/me", headers=a).json()["balance_rupees"] == 1000
    body = {"receiver_email": "b@pay.test", "amount_rupees": 250, "idempotency_key": "key-0001", "note": "chai"}
    r = client.post("/api/transfer", json=body, headers=a)
    assert r.status_code == 201 and r.json()["balance_rupees"] == 750
    again = client.post("/api/transfer", json=body, headers=a)  # retry: no double debit
    assert again.json()["duplicate"] is True and again.json()["balance_rupees"] == 750
    assert client.get("/api/me", headers=b).json()["balance_rupees"] == 1250
    hist = client.get("/api/history", headers=b).json()["transfers"]
    assert hist[0]["direction"] == "received" and hist[0]["amount_rupees"] == 250

def test_guards():
    a = reg("c@pay.test")
    big = {"receiver_email": "b@pay.test", "amount_rupees": 99999, "idempotency_key": "key-0002"}
    assert client.post("/api/transfer", json=big, headers=a).status_code == 422
    self_t = {"receiver_email": "c@pay.test", "amount_rupees": 10, "idempotency_key": "key-0003"}
    assert client.post("/api/transfer", json=self_t, headers=a).status_code == 422
    ghost = {"receiver_email": "nobody@pay.test", "amount_rupees": 10, "idempotency_key": "key-0004"}
    assert client.post("/api/transfer", json=ghost, headers=a).status_code == 404
    assert client.get("/api/me").status_code == 401


def test_ledger_always_balances_and_key_conflict():
    from app import db
    a, b = reg("d@pay.test"), reg("e@pay.test")
    body = {"receiver_email": "e@pay.test", "amount_rupees": "10.50", "idempotency_key": "key-1001"}
    assert client.post("/api/transfer", json=body, headers=a).status_code == 201
    with db.connect() as c:
        total = c.execute("SELECT COALESCE(SUM(amount_paise),0) s FROM ledger_entries").fetchone()["s"]
    assert total == 0  # every debit has a matching credit, welcome grants included
    conflict = dict(body, amount_rupees="11.00")
    assert client.post("/api/transfer", json=conflict, headers=a).status_code == 409
    bad = dict(body, amount_rupees="1.234", idempotency_key="key-1002")
    assert client.post("/api/transfer", json=bad, headers=a).status_code == 422

def test_requests_split_analytics():
    a, b, c = reg("req-a@pay.test"), reg("req-b@pay.test"), reg("req-c@pay.test")
    r = client.post("/api/requests", json={"payer_email": "req-b@pay.test", "amount_rupees": 100, "note": "movie"}, headers=a)
    assert r.status_code == 201
    rid = r.json()["request_id"]
    assert client.post(f"/api/requests/{rid}/pay", headers=b).json()["paid"] is True
    assert client.get("/api/me", headers=a).json()["balance_rupees"] == 1100
    s = client.post("/api/split", json={"emails": ["req-b@pay.test", "req-c@pay.test"], "total_rupees": 300, "note": "dinner"}, headers=a)
    assert s.status_code == 201 and s.json()["share_rupees"] == 150
    an = client.get("/api/analytics", headers=b).json()
    assert an["sent_rupees"] == 100 and an["top_receivers"][0]["email"] == "req-a@pay.test"
    assert client.get("/api/statement.csv", headers=a).status_code == 200
    assert client.get("/api/my-qr", headers=a).headers["content-type"].startswith("image/svg")

def test_upi_handle_pay():
    ra = client.post("/api/auth/register", json={"email": "upi-a@pay.test", "password": "password123", "name": "Asha", "pin": "1234"})
    rb = client.post("/api/auth/register", json={"email": "upi-b@pay.test", "password": "password123", "name": "Bala"})
    assert ra.status_code == 201 and ra.json()["user"]["handle"] == "upi-a@zyngo"
    a = {"Authorization": "Bearer " + ra.json()["token"]}
    lk = client.get("/api/lookup/upi-b@zyngo", headers=a)
    assert lk.status_code == 200 and lk.json()["name"] == "Bala"
    bad = client.post("/api/pay", json={"handle": "upi-b@zyngo", "amount_rupees": 100, "pin": "9999", "idempotency_key": "upi-pay-1"}, headers=a)
    assert bad.status_code == 401
    ok = client.post("/api/pay", json={"handle": "upi-b@zyngo", "amount_rupees": 100, "pin": "1234", "idempotency_key": "upi-pay-1"}, headers=a)
    assert ok.status_code == 201 and ok.json()["balance_rupees"] == 900
