# MoneyHub Pay & Utilities API (Simulated Demo)

> **Notice:** All bank lookups, risk nudges, bank authorisations, and utility purchases in this API are **simulated** for demo purposes. No real funds move.

All `/api/payments/*` and `/api/utilities/*` endpoints require a valid JWT Bearer token:
```http
Authorization: Bearer <access_token>
```
Missing/invalid/expired tokens return `401 Unauthorized`; inactive accounts return `403 Forbidden`. All data is strictly scoped to the authenticated user.

---

## Payment Status Lifecycle

```mermaid
stateDiagram-v2
    [*] --> AWAITING_AUTH: POST /api/payments/initiate
    AWAITING_AUTH --> AUTHORISED: POST /{reference}/authorise (valid 6-digit code)
    AWAITING_AUTH --> DECLINED: 3x wrong code (000000) / Insufficient funds / POST /{reference}/decline
    AWAITING_AUTH --> CANCELLED: POST /{reference}/cancel
    AWAITING_AUTH --> EXPIRED: expires_at passed (10 mins)
```

---

## 1. Beneficiaries & Name Check (`/api/payments`)

### `GET /api/payments/beneficiaries`
Lists active saved beneficiaries for the authenticated user.
- **Response (`200`):** `[{"id": 1, "user_id": 1, "name": "FOLASADE ADEBAYO", "bank_name": "First Bank", "account_number": "2012345678", "initials": "FA", "verified": true, "is_active": true}]`

### `POST /api/payments/verify-account`
Simulated Mono account name lookup.
- **Request:** `{"account_number": "0123456789", "name": "Ngozi Okafor"}`
- **Response (`200`):** `{"account_number": "0123456789", "registered_name": "NGOZI CHINWE OKAFOR", "match": true, "message": "Simulated lookup: Account name matched."}`
- **Errors:** `400` if `account_number` is not exactly 10 digits.

### `POST /api/payments/beneficiaries`
Saves a new verified beneficiary (name must match simulated lookup).
- **Request:** `{"name": "Ngozi Okafor", "bank_name": "GTBank", "account_number": "0123456789"}`
- **Errors:** `400` on invalid/unmatched account or duplicate active beneficiary for same user + account number.

### `DELETE /api/payments/beneficiaries/{id}`
Soft deletes (`is_active = false`) an owned active beneficiary.
- **Errors:** `404` if not found or owned by another user.

---

## 2. Risk Review & Two-Step Payment Authorisation (`/api/payments`)

### `POST /api/payments/review`
Validates accounts, balance (`amount >= 1`), and returns risk nudges + `DEMO_TRANSFER_FEE` (`0.0`) without creating a record.
- **Request:**
```json
{
  "from_account_id": 1,
  "kind": "person",
  "beneficiary_account": "3098765432",
  "beneficiary_name": "Musa Ibrahim",
  "beneficiary_bank": "Zenith Bank",
  "amount": 120000,
  "narration": "Invoice",
  "urgent": true
}
```
- **Response (`200`):** `{"risk": {"level": "stop", "warnings": ["Large payment to a new beneficiary.", "Pressure to hurry is a common scam sign."]}, "fee": 0.0, "from": {...}, "to": {...}, "amount": 120000.0}`

### `POST /api/payments/initiate`
Creates an `AWAITING_AUTH` transfer (`MH` + 10 hex chars, expires in 10 minutes) without deducting balance.
- **Request:** Same as `/review` plus `"save_beneficiary": true|false`. For own transfers, pass `"kind": "own"`, `"from_account_id"`, `"dest_account_id"`, `"amount"`.
- **Errors:** `409 Conflict` if an identical `AWAITING_AUTH` payment was created in the last 10 minutes.

### `POST /api/payments/{reference}/authorise`
Simulates bank authorisation with a 6-digit code.
- **Request:** `{"code": "123456"}` (`"000000"` simulates an incorrect code; 3 wrong tries -> `DECLINED`).
- **Errors:** `404` if not found/owner, `400` if not `AWAITING_AUTH`, invalid code format, or wrong code (< 3 tries).

### `POST /api/payments/{reference}/decline` & `POST /api/payments/{reference}/cancel`
Transition `AWAITING_AUTH` to `DECLINED` (`"Declined at the bank"`) or `CANCELLED` (`"Cancelled before authorisation"`).

### `GET /api/payments` & `GET /api/payments/{reference}` & `GET /api/payments/transfers`
List/fetch user payments (lazily expiring stale `AWAITING_AUTH` rows and returning `can_resume`).

### `POST /api/payments/send` *(Deprecated)*
Legacy one-step transfer kept for backward compatibility (requires JWT).

---

## 3. Utilities (`/api/utilities`)

- **`GET /api/utilities/catalog`**: Returns networks (`MTN`, `Airtel`, `Glo`, `9mobile`), data bundles, TV plans, and meter types.
- **`POST /api/utilities/purchase`**: Authorises with user `pin` (`401` on wrong PIN, no debit). Supports `airtime`, `data`, `electricity` (returns fake `dddd-dddd-dddd-dddd-dddd` token), and `cable`.
- **`GET /api/utilities/history?limit=5`**: Returns recent utility purchases (newest first).

---

## Replacing Simulated Providers with Real Mono / Biller
1. **`app/services/lookup_service.py`**: Replace `SimulatedLookupService.lookup(account_number)` with a call to Mono's Account Lookup API (`/v2/lookup/account-number`).
2. **Authorisation (`app/routers/payment.py` `/initiate` + `/authorise`)**: Replace simulated `bank_session` and code check with Mono DirectPay `/payments/initiate`, redirect URL, and webhook/verify callback.
3. **`app/services/biller_service.py`**: Replace `SimulatedBillerService.purchase(...)` with a live Nigerian biller aggregator (e.g., VTpass / Paystack / Flutterwave Bills) while keeping `/api/utilities/*` unchanged.

