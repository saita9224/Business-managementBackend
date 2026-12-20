# BizzMan — System Architecture & Data Flow

End-to-end view of how the backend works: request routing, multi-tenancy,
GraphQL schema composition, app relationships, and offline sync.

---

## 1. High-Level Request Flow

```mermaid
flowchart TD
    Client["Client apps<br/>(Web / Android / POS terminal)"]
    Nginx["Nginx<br/>TLS termination, static/media"]
    Gunicorn["Gunicorn + Uvicorn (ASGI)<br/>3 workers, :8000"]

    subgraph Django["Django request pipeline"]
        MW1["TenantMainMiddleware<br/>(django-tenants)<br/>resolve domain → schema"]
        MW2["XTenantMiddleware<br/>(dev only: X-Tenant header)"]
        MW3["RequestLoggingMiddleware<br/>request_id, tenant, user"]
        MW4["CorsMiddleware → Security →<br/>Session → CSRF → Auth"]
    end

    subgraph Routing["URL routing"]
        PUB["/auth/ → public_schema<br/>(register, login, googleAuth,<br/>password reset)"]
        SUP["/super/graphql/ → super_admin_schema<br/>(SuperAdmin login, list_tenants)"]
        TEN["/graphql/ → tenant schema<br/>(all business operations)"]
        REST["/api/tenants/, /admin/,<br/>/health/live/, /health/ready/"]
    end

    subgraph GraphQL["Tenant GraphQL endpoint"]
        Ext1["DepthLimitExtension<br/>(max depth 12)"]
        Ext2["JWTMiddleware<br/>(Bearer token → Employee)"]
        Ext3["GraphQLLoggingExtension<br/>(outcome, duration, errors)"]
        Resolvers["App resolvers<br/>employees · expenses · inventory<br/>POS · hr · reports · sync · tenants"]
    end

    DB[("PostgreSQL 16<br/>schema-per-tenant<br/>public + tenant schemas")]
    Sentry["Sentry<br/>(errors + traces)"]
    SMTP["SMTP<br/>(verification & reset emails)"]

    Client --> Nginx --> Gunicorn --> MW1 --> MW2 --> MW3 --> MW4
    MW4 --> Routing
    Routing --> PUB
    Routing --> SUP
    Routing --> TEN
    Routing --> REST
    TEN --> Ext1 --> Ext2 --> Ext3 --> Resolvers
    Resolvers --> DB
    Resolvers -.->|errors| Sentry
    PUB -.->|PIN emails| SMTP
```

**Key point:** `TenantMainMiddleware` sets the PostgreSQL `search_path` to the
tenant's schema before any view runs. Every ORM query in resolvers transparently
hits that tenant's tables — there is no manual tenant filtering in business code.

---

## 2. Multi-Tenancy Model (django-tenants)

```mermaid
flowchart LR
    subgraph PublicSchema["public schema (shared)"]
        B["Business<br/>(TenantMixin, auto_create_schema)"]
        D["Domain<br/>(DomainMixin: subdomain → tenant)"]
        SA["SuperAdmin"]
        PR["PendingRegistration<br/>(email + PIN, 30 min)"]
        PWR["PasswordResetRequest<br/>(email+schema, 15 min)"]
        EI["EmailIndex<br/>(email → schema fast lookup)"]
    end

    subgraph TenantSchema["tenant schema (e.g. hoppers_hotel)"]
        EMP["Employee + Roles/Permissions"]
        INV["Inventory<br/>Product, Category,<br/>StockMovement, Reasons"]
        POSM["POS<br/>Menu, Sessions, Receipts,<br/>Orders, Payments, Credit,<br/>CashMovement"]
        EXP["Expenses<br/>ExpenseItem, ExpensePayment,<br/>Supplier"]
        HRM["HR<br/>Attendance, Leave,<br/>Salary, Contracts"]
        RPT["Reports (read models)"]
        SYN["Sync (push/pull)"]
    end

    B -->|1:1 schema| TenantSchema
    D -->|points to| B
    EI -.->|login routing| B
    PR -.->|verify → create| B
```

- **`SHARED_APPS`**: `tenants`, `authentication` (+ infra) — live in `public`.
- **`TENANT_APPS`**: `employees`, `expenses`, `inventory`, `POS`, `hr`,
  `reports`, `sync` — tables exist once per tenant schema.
- **Registration flow**: `requestRegistration` (public schema) → email PIN →
  `verifyRegistration` → creates `Business` + `Domain` + tenant schema +
  admin `Employee`.
- **Login routing**: `EmailIndex` maps email → schema so the backend knows
  which tenant schema to authenticate against.

---

## 3. GraphQL Schema Composition

```mermaid
flowchart TD
    subgraph Root["backend/schema.py — tenant schema"]
        Q["Query mixin"]
        M["Mutation mixin"]
    end

    Q --> AQ["AuthQuery"]
    Q --> EQ["EmployeeQuery"]
    Q --> XQ["ExpenseQuery"]
    Q --> IQ["InventoryQuery"]
    Q --> PQ["POSQuery"]
    Q --> HQ["HRQuery"]
    Q --> RQ["ReportQuery"]
    Q --> SQ["SyncQuery (pullChanges)"]
    Q --> TQ["TenantQuery"]

    M --> AM["AuthMutation"]
    M --> EM["EmployeeMutation"]
    M --> XM["ExpenseMutation"]
    M --> IM["InventoryMutation"]
    M --> PM["POSMutation"]
    M --> HM["HRMutation"]
    M --> SM["SyncMutation (pushChanges)"]
    M --> TM["TenantMutation"]

    subgraph Public["backend/public_urls.py — public schema"]
        PS["PublicMutation<br/>= SocialAuthMutation + AuthMutation<br/>(register/login/reset/google)"]
        SAS["SuperAdminMutation<br/>(super_admin_login, list_tenants)"]
    end
```

Every request passes through `JWTMiddleware` (tenant schema) which resolves the
`Bearer` JWT to an `Employee` and enforces role-based permissions per resolver.

---

## 4. Domain Relationships (per tenant schema)

```mermaid
erDiagram
    EMPLOYEE ||--o{ ROLE_ASSIGNMENT : has
    ROLE ||--o{ ROLE_PERMISSION : grants
    PERMISSION ||--o{ ROLE_PERMISSION : defined_by

    CATEGORY ||--o{ PRODUCT : groups
    PRODUCT ||--o{ STOCK_MOVEMENT : tracks
    STOCK_MOVEMENT_REASON ||--o{ STOCK_MOVEMENT : explains
    STOCK_MOVEMENT_REASON ||--o{ REASON_PRODUCT : bom
    PRODUCT ||--o{ REASON_PRODUCT : bom_item

    MENU_CATEGORY ||--o{ MENU_ITEM : contains
    MENU_ITEM }o--|| PRODUCT : "optional link (auto-deduct)"
    MENU_ITEM }o--|| STOCK_MOVEMENT_REASON : "optional reason"

    POS_SESSION ||--o{ RECEIPT : contains
    RECEIPT ||--|| ORDER : "1:1 sale"
    ORDER ||--|{ ORDER_ITEM : lines
    ORDER_ITEM }o--|| PRODUCT : sold_item
    RECEIPT ||--|{ PAYMENT : paid_by
    RECEIPT ||--o| CREDIT_ACCOUNT : "if unpaid/credit"
    POS_SESSION ||--|{ CASH_MOVEMENT : drawer
    CASH_MOVEMENT }o--o| RECEIPT : "sale cash"
    CASH_MOVEMENT }o--o| EXPENSE_PAYMENT : "expense cash"
    CASH_MOVEMENT }o--o| SALARY_PAYMENT : "salary cash"

    SUPPLIER ||--o{ EXPENSE_ITEM : bills
    PRODUCT }o--o| EXPENSE_ITEM : "restock link"
    EXPENSE_ITEM ||--|{ EXPENSE_PAYMENT : paid_by

    EMPLOYEE ||--o{ EMPLOYEE_CONTRACT : "HR terms"
    EMPLOYEE ||--o{ ATTENDANCE_RECORD : checks_in
    EMPLOYEE ||--o{ LEAVE_REQUEST : requests
    EMPLOYEE ||--o{ SALARY_RECORD : monthly
    SALARY_RECORD ||--|{ SALARY_PAYMENT : installments
```

### How a sale flows through the domains

```mermaid
sequenceDiagram
    participant T as POS Terminal (offline-capable)
    participant API as GraphQL API
    participant DB as Tenant schema

    T->>API: pushChanges (receipt + order + items + payments)
    API->>DB: Receipt (status, totals, cogs)
    API->>DB: Order + OrderItems (snapshot prices)
    API->>DB: Payments (cash/mobile/credit split)
    alt credit portion
        API->>DB: CreditAccount (customer, due_date)
    end
    API->>DB: StockMovement OUT per item<br/>(reason = sale-related)
    API->>DB: Product.current_stock recomputed<br/>from movement sums
    API->>DB: CashMovement IN (cash portion)<br/>linked to session + receipt
    API->>DB: COGS snapshot on Receipt
```

### How stock & expenses interact

```mermaid
flowchart LR
    subgraph Stock["Inventory"]
        P["Product<br/>current_stock = Σ IN − Σ OUT"]
        SM["StockMovement<br/>IN / OUT + reason"]
        R["StockMovementReason<br/>requires_expense?<br/>is_sale_related?<br/>requires_verification?"]
    end

    subgraph Money["Expenses"]
        EI["ExpenseItem<br/>(supplier, qty, price)"]
        EP["ExpensePayment<br/>(installments)"]
    end

    R -->|"requires_expense = true"| EI
    EI -->|"restock"| SM
    SM --> P
    EP -->|"cash out"| CM["CashMovement OUT"]
    EP -.->|"optional pos_session"| PS["POSSession drawer"]
```

---

## 5. Offline-First Sync (the `sync` app)

The POS terminal works offline and reconciles via two GraphQL operations:

```mermaid
flowchart TD
    subgraph Device["POS device (local DB)"]
        LocalWrites["Sales, stock movements,<br/>expenses recorded offline<br/>with client_id (UUID)"]
    end

    subgraph Server["sync app"]
        PUSH["pushChanges mutation<br/>idempotent upserts by client_id"]
        PULL["pullChanges query<br/>changes since last_pulled_at"]
        PERM["TABLE_PERMISSIONS<br/>per-table permission gate"]
    end

    subgraph Tables["21 synced tables"]
        T1["products, categories"]
        T2["menu_categories, menu_items"]
        T3["pos_sessions, receipts, orders,<br/>order_items, payments,<br/>credit_accounts, cash_movements"]
        T4["expenses, expense_payments"]
        T5["stock_movements, reasons"]
        T6["attendance, leave, salary,<br/>salary_payments, employees,<br/>employee_contracts"]
    end

    LocalWrites -->|"batch push"| PUSH
    PUSH --> T1 & T2 & T3 & T4 & T5 & T6
    PULL --> PERM
    PERM -->|"created/updated/deleted<br/>filtered by user perms"| T1 & T2 & T3 & T4 & T5 & T6
    T1 & T2 & T3 & T4 & T5 & T6 -->|"delta JSON"| Device
```

- **`client_id`** UUIDs on key models make pushes idempotent — re-sending the
  same offline sale never duplicates it.
- **`pullChanges`** returns `{created, updated, deleted}` per table since a
  timestamp; users only receive tables their role permissions allow
  (`TABLE_PERMISSIONS` in `sync/pull.py`). Admin role gets everything (`*`).
- Serializers flatten relations (e.g. `supplier_name`, `employee_name`) so the
  device doesn't need joins.

---

## 6. Cross-Cutting Concerns

| Concern | Where | How |
|---|---|---|
| **AuthN** | `authentication` app + `JWTMiddleware` | JWT access (1h) + refresh (30d); PIN email verification for registration/password reset |
| **AuthZ** | `employees` roles/permissions + per-resolver checks | Permission codes like `pos.create_order`, `inventory.stock.view`; Admin bypasses |
| **Tenancy** | `TenantMainMiddleware` + `XTenantMiddleware` | Domain → schema; dev uses `X-Tenant` header |
| **Observability** | `RequestLoggingMiddleware`, `GraphQLLoggingExtension`, Sentry | JSON logs → journald; per-operation outcome/duration/error types |
| **Protection** | `DepthLimitExtension`, throttling (`rate_limit_ip`) | Max query depth 12; rate limits on auth mutations |
| **Health** | `/health/live/`, `/health/ready/` | Liveness always 200; readiness checks DB `SELECT 1` |

---

## 7. End-to-End Example: "Sell a meal, pay half cash / half credit"

1. **Device** records receipt offline → `pushChanges`.
2. **JWTMiddleware** authenticates the cashier `Employee`, checks
   `pos.create_order` permission.
3. **Resolvers** write `Receipt → Order → OrderItems → Payments` and a
   `CreditAccount` for the unpaid half.
4. **Inventory hooks** create `StockMovement OUT` rows per item (via the
   menu item's linked `Product`/`StockMovementReason`), updating stock.
5. **Cash drawer** gets a `CashMovement IN` for the cash portion, tied to the
   `POSSession`.
6. **Reports** aggregate receipts/payments/COGS for dashboards.
7. **Other devices** receive the new rows on their next `pullChanges`.

---

## 8. Auth & Onboarding Flows (public schema)

```mermaid
sequenceDiagram
    participant U as User
    participant API as /auth/ (public_schema)
    participant DB as public schema
    participant SMTP as Email

    Note over U,DB: Registration
    U->>API: requestRegistration(email, business_name, password)
    API->>DB: PendingRegistration (PIN hash, 30-min expiry)
    API->>SMTP: verification PIN
    U->>API: verifyRegistration(email, pin, admin details)
    API->>DB: Business + Domain + tenant schema<br/>+ admin Employee + EmailIndex
    API-->>U: tenant JWT

    Note over U,DB: Password login
    U->>API: login(email, password)
    API->>DB: EmailIndex → schema_name<br/>Employee.check_password in tenant schema
    API-->>U: access JWT (1h) + refresh JWT (30d)

    Note over U,DB: Google sign-in
    U->>API: googleAuth(id_token)
    API->>DB: find/create Employee via Google identity
    API-->>U: access + refresh JWT
```

- All of the above run on the **public schema** — no tenant context needed.
- `EmailIndex` is the fast path that maps an email to a tenant schema without
  scanning every schema.
- SuperAdmin uses a separate `/super/graphql/` endpoint with its own JWT
  (`create_super_admin_jwt`) and IP rate limiting (5 attempts / 15 min).

---

## 9. `pushSync` Internals (offline write path)

```mermaid
flowchart TD
    A["pushSync(mutations: [...])"] --> B{"authenticated?"}
    B -- no --> X["GraphQLError"]
    B -- yes --> C["rate limit:<br/>60 batches/min/user"]
    C --> D["for each SyncMutationInput"]
    D --> E{"mutation_type<br/>in SYNC_MUTATION_REGISTRY?"}
    E -- no --> R1["VALIDATION_ERROR"]
    E -- yes --> F{"user has<br/>entry.permission?"}
    F -- no --> R2["PERMISSION_DENIED"]
    F -- yes --> G["transaction.atomic()"]
    G --> H["handler(user, payload, client_id)"]
    H --> I{"created?"}
    I -- yes --> R3["SUCCESS"]
    I -- no --> R4["DUPLICATE_IGNORED<br/>(client_id already exists)"]
    H -.->|ValidationError| R5["VALIDATION_ERROR"]
    H -.->|Exception| R6["INTERNAL_ERROR<br/>(logged, batch continues)"]
    R1 & R2 & R3 & R4 & R5 & R6 --> J["PushSyncPayload(results)"]
```

Key properties:

- **Per-item atomicity** — each mutation is its own transaction; one bad item
  doesn't roll back the rest of the batch (partial success).
- **Idempotency** — handlers look up `client_id` first; replays return
  `DUPLICATE_IGNORED` instead of double-writing.
- **Permission per item** — the registry maps each mutation type to a required
  permission code, checked via `require_permission`.

---

## 10. Reports — Read-Only Aggregations

`reports` has **no models** — every field is a `@permission_required` resolver
that aggregates operational tables on the fly:

```mermaid
flowchart LR
    subgraph Sources["Source tables"]
        RC["Receipt / Payment / OrderItem"]
        EX["ExpenseItem / ExpensePayment"]
        ST["StockMovement / Product"]
        HR["SalaryRecord / SalaryPayment"]
        AT["AttendanceRecord / LeaveRequest / EmployeeContract"]
        CR["CreditAccount"]
        CM["POSSession / CashMovement"]
    end

    subgraph Reports["ReportQuery fields"]
        SR["sales_report<br/>product_performance_report"]
        ER["expense_report"]
        SHR["stock_health_report"]
        PR["payroll_report"]
        AR["attendance_report"]
        CER["credit_exposure_report"]
        CPR["cash_position_report"]
    end

    RC --> SR
    RC --> CPR
    CM --> CPR
    EX --> ER
    ST --> SHR
    HR --> PR
    AT --> AR
    CR --> CER
```

Notable logic:

- **`stock_health_report`** computes stock as all-time `Σ IN − Σ OUT` from
  `StockMovement` (not a stored column), plus trailing-30-day average daily
  usage → `stock_coverage_days`, and OK/LOW/OUT status vs `reorder_level`.
- **`cash_position_report`** reconciles `opening_cash + cash_sales +
  cash_in − cash_out − salary_cash_out` against `closing_cash` → `variance`
  per session or date range.
- **`attendance_report`** merges `AttendanceRecord` statuses with approved
  `LeaveRequest` days and `EmployeeContract.working_days_per_week`.

---

## 11. Deployment Topology (production)

```mermaid
flowchart TD
    Internet["Internet"] --> CF["Cloudflare / DNS<br/>api.bizzman.hoppers.ink"]
    CF --> NGX["Nginx on VPS<br/>TLS, static /media/, proxy → :8000"]
    NGX --> GS["3× Gunicorn Uvicorn workers<br/>business-management.service"]
    GS --> PG[("PostgreSQL 16<br/>public + tenant schemas")]
    GS --> SMTP2["SMTP (email)"]
    GS -.-> SENTRY["Sentry SaaS"]
    GS -.->|stdout JSON| JRN["journald<br/>→ logrotate"]
    CRON["cron: backup.sh<br/>daily pg_dump, 14-day retention"] --> PG
```

- Single VPS (Ubuntu 24.04), Django 5.2 + Strawberry GraphQL + django-tenants.
- `manage.py migrate` migrates **all** schemas (public + every tenant).
- Health endpoints `/health/live/` and `/health/ready/` are wired into both
  `backend/urls.py` and `backend/public_urls.py` for uptime monitoring.
