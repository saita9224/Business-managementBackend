# Backdating Transactions — Frontend Integration Guide

Backend support for recording transactions on a **past business date** is implemented.
Use this when staff reconcile the next morning and need to enter yesterday's
missed expenses, stock movements, or cash movements.

## Concepts

Every backdatable record now carries **two timestamps**:

| Field | Meaning | Set by |
|---|---|---|
| Business timestamp (`occurred_at` / `paid_at` / `expense_date`) | When the transaction actually happened | **User input** (date picker) |
| `created_at` | When it was entered into the system (audit trail) | Server, always `now` |

All backdatable types also expose **`isBackdated: Boolean`** — `true` when the
business date is before today. Use it to show a "Backdated" badge in lists.

## Guardrails (enforced server-side)

- **No future dates** — rejected with a validation error.
- **Max 31 days back** (`MAX_BACKDATE_DAYS`) — older dates rejected.
- **Past dates require a permission** — the acting user must hold the app's
  backdate permission or be in the **Admin** role:
  - `pos.backdate` — cash movements
  - `expenses.backdate` — expenses and expense payments
  - `inventory.backdate` — stock in/out
- Same-day earlier times are **not** backdated and need no special permission.
- Backdated entries still respect `clientId` idempotency for offline sync.

> **Action needed post-deploy**: run `load_permissions_all_tenants()` so the new
> permission codes exist, then grant `*.backdate` to the roles that should be
> allowed (e.g. managers). Admin bypasses automatically.

## GraphQL changes

### 1. Cash movement — `recordCashMovement`

```graphql
mutation RecordCashMovement($input: CashMovementInput!) {
  recordCashMovement(input: $input) {
    id
    direction
    category
    amount
    occurredAt        # business timestamp
    isBackdated
    createdAt
  }
}
```

`CashMovementInput` new field:

```graphql
input CashMovementInput {
  direction: String!
  category: String!
  amount: Float!
  method: String = "CASH"
  pos_session_id: ID
  reference: String
  notes: String = ""
  occurred_at: DateTime   # NEW — omit for "now"
  client_id: String
}
```

Send `occurred_at` as an ISO-8601 datetime (e.g. `"2026-12-06T18:30:00+03:00"`).
For offline sync payloads the same key is accepted as `occurred_at` /
`occurredAt` (ISO string or epoch ms).

### 2. Expense — `createExpense`

`ExpenseInput` new field:

```graphql
input ExpenseInput {
  # ...existing fields...
  expense_date: Date       # NEW — business date (YYYY-MM-DD)
}
```

- `expense_date` sets `ExpenseItem.expense_date` and `isBackdated`.
- If `amount_paid` (initial payment) is also supplied, the payment's `paid_at`
  is set to **start of `expense_date`** automatically — no extra field needed.
- The auto-created stock movement (when linking inventory) inherits the same date.

Returned `ExpenseItemType` now includes:

```graphql
type ExpenseItemType {
  # ...existing fields...
  expenseDate: Date!
  isBackdated: Boolean!
}
```

### 3. Expense balance payment — `payBalance`

`PayBalanceInput` new field:

```graphql
input PayBalanceInput {
  expense_id: Int!
  amount: Decimal!
  client_id: String
  method: String
  reference: String
  pos_session_id: Int
  paid_at: DateTime        # NEW — omit for "now"
}
```

`ExpensePaymentType` now includes `isBackdated: Boolean!`.
For cash payments, the linked `CashMovement` inherits `paid_at` and
`isBackdated` automatically.

### 4. Stock in — `addStock`

`AddStockInput` new field:

```graphql
input AddStockInput {
  # ...existing fields...
  occurred_at: DateTime    # NEW — omit for "now"
}
```

### 5. Stock out — `removeStock`

`RemoveStockInput` new field:

```graphql
input RemoveStockInput {
  # ...existing fields...
  occurred_at: DateTime    # NEW — omit for "now"
}
```

`StockMovementType` now includes:

```graphql
type StockMovementType {
  # ...existing fields...
  occurredAt: DateTime!
  isBackdated: Boolean!
}
```

> **Note**: `removeStock` still validates against **current** stock. A
> backdated deduction can fail with "Insufficient stock" if stock has since
> moved — surface that error to the user rather than working around it.

## Offline sync (push) payload keys

| Mutation type | Accepted keys |
|---|---|
| `record_cash_movement` | `occurred_at` or `occurredAt` (ISO or epoch ms) |
| `pay_balance` | `paid_at` or `paidAt` |
| `create_expense` | `expense_date` or `expenseDate` (`YYYY-MM-DD`) |
| `add_stock` / `remove_stock` | `occurred_at` or `occurredAt` |

## Pull sync additions

The `sync/pull` serializers now emit:

- `expenses[]`: `expense_date` (ISO date), `is_backdated`
- `expense_payments[]`: `is_backdated`
- `stock_movements[]`: `occurred_at` (epoch ms), `is_backdated`
- `cash_movements[]`: `is_backdated`

Update local DB schemas / mappers accordingly.

## Reports — what changed

- `expenseReport` now buckets expenses by **`expense_date`** (was `created_at`).
  Backdated expenses appear under the day they were incurred.
- `stockHealthReport` period movements and 30-day usage now filter on
  **`occurred_at`** (was `created_at`).
- `cashPositionReport` already used `occurred_at` / `paid_at` — backdated
  cash-outs and expense payments now correctly affect the **past session's**
  expected cash and variance.
- `stockMovements` query orders by `occurred_at` desc.

## UX recommendations

1. **Date picker** on expense form, stock in/out form, and cash movement sheet —
   default today, allow past dates within 31 days.
2. **"Backdated" badge** wherever `isBackdated === true` (expense lists, payment
   history, stock movement history, cash ledger).
3. **Next-morning flow**: a "Record for [yesterday]" shortcut that presets the
   date picker to yesterday.
4. **Closed-session warning**: when `occurred_at`/`paid_at`/`expense_date`
   belongs to a past day, warn that it will change that day's cash-up variance
   and reports (this is intended — it corrects the books).
5. **Handle permission errors**: a `Permission denied: *.backdate` validation
   error means the user's role lacks the backdate permission — prompt a manager
   or hide the date picker for unauthorized roles (check role permissions client-side).

## Example: backdated cash-out (yesterday, 6pm)

```json
{
  "input": {
    "direction": "OUT",
    "category": "OWNER_DRAW",
    "amount": 5000,
    "method": "CASH",
    "occurred_at": "2026-12-06T18:00:00+03:00",
    "client_id": "9f1c2a3e-..."
  }
}
```

Response includes `occurredAt` = the supplied time and `isBackdated` = `true`.
Yesterday's `cashPositionReport` will now include this 5,000 outflow.
