# ZynGo — Money moves. Ledger proves it.

A wallet + payments backend built on a **double-entry ledger** (Python + FastAPI + SQLite).
Every transfer writes a debit and a credit entry that sum to zero, inside one atomic
transaction. Balances are always derived from the ledger — never stored as a mutable number.

## Why this is powerful
- **Double-entry accounting** — the same model banks use; money is never created or lost
- **Idempotency keys** — retrying a payment never debits twice
- **Atomic transfers** — balance check + debit + credit in one locked transaction
- **Integer paise** — no floating-point money bugs
- **Hashed passwords & session tokens** — raw secrets are never stored

## Features
UPI-style ZynGo IDs (name@zyngo) with receiver verification + UPI PIN
Money requests (ask + one-tap pay) · split bills equally · spending analytics · personal pay QR · CSV statement export
Accounts with ₹1,000 welcome balance · instant transfers by email · full history ·
ledger statement · insufficient-funds / self-transfer / unknown-receiver guards

## Run locally
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload   # http://127.0.0.1:8000
python -m pytest -q
```

## API
| Method | Path | Purpose |
|---|---|---|
| POST | `/api/auth/register` · `/api/auth/login` | Accounts |
| GET | `/api/me` | Profile + balance |
| POST | `/api/transfer` | Send money (idempotency key required) |
| GET | `/api/history` | Transfers sent/received |
| GET | `/api/statement` | Raw ledger entries |

Built by **Avinash Reddy**
