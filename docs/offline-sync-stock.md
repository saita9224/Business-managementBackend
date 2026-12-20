# Offline Sync — Stock Count & Balance Return

Backend contract for pushing stock counts and balance returns via `pushSync`
and consuming them via `pullChanges`.

## Balance Return (existing `ADD_STOCK` path — now fully offline-safe)

Balance returns are plain `ADD_STOCK` sync items. The payload now supports
the balance-return linkage that was previously dropped:

```json
{
  "client_id": "<uuid per return line>",
  "mutation_type": "ADD_STOCK",
  "payload": {
    "product_id": "<product id or client_id>",
    "quantity": 2.5,
    "reason": "KITCHEN_RETURN",
    "funded_by_business": false,
    "balance_return_for_reason_id": "<OUT reason id, e.g. KITCHEN>",
    "notes": "optional",
    "occurred_at": "2026-12-19T10:00:00+00:00",
    "packaging": "optional packaging label"
  }
}
```

- `balance_return_for_reason_id` accepts a server reason ID or client UUID.
- The referenced reason must be active, sale-related, and OUT-applicable —
  same validation as the online `addStock` mutation.
- `occurred_at` is backdatable within 31 days; requires `inventory.backdate`
  permission when the date is before today.
- Idempotent via `client_id` — safe to retry.

`pullChanges` → `stock_movements` rows now include
`balance_return_for_reason_id` so other devices can reconstruct the link.

## Stock Count — `SUBMIT_STOCK_COUNT` (new)

One sync item per count session (batch). Permission required:
`inventory.stock.adjust`.

```json
{
  "client_id": "<uuid for the whole count batch>",
  "mutation_type": "SUBMIT_STOCK_COUNT",
  "payload": {
    "occurred_at": "2026-12-19T10:00:00+00:00",
    "counts": [
      {
        "product_id": "<product id or client_id>",
        "counted_quantity": 10,
        "client_id": "<uuid per count line — REQUIRED for idempotency>"
      }
    ]
  }
}
```

### Semantics

- **`system_quantity` / `difference` are computed server-side when the push
  lands**, not when the count was physically done. Stock may have moved
  between count time and sync time — the stored difference reflects server
  state at sync.
- Each count line becomes a `PENDING` `StockReconciliation`. Approve/reject
  remain **online-only** mutations (`approveReconciliation` /
  `rejectReconciliation`).
- **Idempotency is per count line** via each entry's `client_id`. Replaying
  the same batch returns `DUPLICATE_IGNORED`-style results for already-seen
  lines and only inserts new ones. Always generate a stable UUID per line
  and persist it locally until the push succeeds.
- `occurred_at` applies to the whole batch; backdating requires
  `inventory.backdate`.

### Response (`payload_response`)

```json
{
  "reconciliations": [
    {
      "reconciliation_id": 123,
      "product_id": 42,
      "counted_quantity": 10.0,
      "system_quantity": 8.0,
      "difference": 2.0,
      "status": "PENDING",
      "client_id": "<uuid>"
    }
  ]
}
```

## pullChanges — `stock_reconciliations` (new table)

Available to users with `inventory.stock.adjust`. Change channels:

- **`created`**: new counts (`counted_at > lastPulledAt`)
- **`updated`**: status changes — approve/reject (`updated_at > lastPulledAt`)

Row shape:

```json
{
  "id": "123",
  "client_id": "<uuid or null>",
  "product_id": "42",
  "system_quantity": 8.0,
  "counted_quantity": 10.0,
  "difference": 2.0,
  "status": "PENDING | APPROVED | REJECTED",
  "counted_by_id": "3",
  "counted_at": 1766112000000,
  "occurred_at": 1766112000000,
  "is_backdated": false,
  "approved_by_id": null,
  "approved_at": null,
  "notes": null,
  "updated_at": 1766112000000
}
```

Timestamps are epoch milliseconds. Upsert by `id`; `client_id` lets the
originating device correlate pushed lines with server rows.

## Online GraphQL parity

The `submitReconciliation` mutation accepts the same fields
(`counts[].client_id`, `occurred_at`) and `StockReconciliationType` exposes
`client_id`, `occurred_at`, `is_backdated` — so online and offline submits
produce identical records.
