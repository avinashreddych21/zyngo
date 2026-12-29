# ZynGo learning notes
- Double-entry: transfer = debit sender (-x) + credit receiver (+x); entries sum to zero.
- Balance = SUM(ledger entries), so it can always be audited and rebuilt.
- Idempotency: unique key per payment intent; retry returns the original transfer.
- Atomicity: BEGIN IMMEDIATE locks writes while checking balance, preventing race overspend.
- Money in integer paise avoids float rounding (0.1 + 0.2 != 0.3).
Exercise: explain what happens if the server crashes between debit and credit (answer: transaction rolls back, neither entry exists).

## Locked theme (approved 29 Dec 2026)
White-dominant payment theme. White background/cards, Midnight Blue #102552 primary,
Turquoise #99E1D9 accent, Pink #F7A6C1 + Sunlit Yellow #FFC72C soft highlights,
Obsidian Black #0C0C0C text. Crimson #8B1221 errors only.

## Day 1 (29 Dec 2026) — core perfect
- Welcome grant is also double-entry: system account debited, user credited; whole ledger sums to zero.
- Idempotency key is scoped per sender; same key + different amount/receiver = 409 conflict.
- Amounts use Decimal with max 2 places, stored as integer paise (no float money).
- CI workflow runs pytest on every push. Tests: 3 passing.
