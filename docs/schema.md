# Marketplace schema

All primary keys use UUIDv4, with the location ping primary key also including its recorded time. Mutable models have UTC `created_at` and `updated_at` timestamps. Append-only tables have `created_at`. ORM updates maintain `updated_at`. Status fields are CHECK-constrained text. Foreign keys restrict deletion. Users and addresses have explicit soft-delete timestamps.

```mermaid
erDiagram
    jobs ||--o{ approval_codes : job_id
    users ||--o{ approval_codes : created_by
    job_items |o--o{ approval_codes : item_id
    technician_profiles ||--o{ cash_settlements : technician_id
    users ||--o{ cash_settlements : recorded_by
    service_areas
    jobs {
        timestamptz queued_at
        timestamptz stuck_alerted_at
        timestamptz work_done_alerted_at
        timestamptz manual_dispatch_at
    }
    technician_profiles {
        integer release_count
    }
    outbox_events {
        timestamptz failed_at
    }
    settings
    app_config
    users ||--o{ user_roles : "user_id"
    roles ||--o{ user_roles : "role_id"
    users ||--o{ devices : "user_id"
    users ||--o{ refresh_tokens : "user_id"
    devices ||--o{ refresh_tokens : "device_id"
    refresh_tokens |o--o{ refresh_tokens : "replaced_by_id"
    users |o--o{ audit_logs : "actor_user_id"
    service_categories ||--o{ services : "category_id"
    services ||--o{ service_prices : "service_id"
    users ||--o{ addresses : "user_id"
    users ||--o| customer_profiles : "user_id"
    addresses |o--o{ customer_profiles : "default_address_id"
    users ||--o| technician_profiles : "user_id"
    technician_profiles ||--o{ technician_skills : "technician_id"
    service_categories ||--o{ technician_skills : "category_id"
    technician_profiles ||--o{ technician_documents : "technician_id"
    users |o--o{ technician_documents : "reviewed_by"
    users ||--o{ jobs : "customer_id"
    service_categories ||--o{ jobs : "category_id"
    technician_profiles |o--o{ jobs : "assigned_technician_id"
    addresses ||--o{ jobs : "address_id"
    services ||--o{ jobs : "service_id"
    technician_profiles ||--o{ technician_location_pings : "technician_id"
    jobs |o--o{ technician_location_pings : "job_id"
    jobs ||--o{ job_status_events : "job_id"
    users |o--o{ job_status_events : "actor_user_id"
    jobs ||--o{ job_dispatch_offers : "job_id"
    technician_profiles ||--o{ job_dispatch_offers : "technician_id"
    jobs ||--o{ job_items : "job_id"
    users ||--o{ job_items : "proposed_by"
    jobs ||--o{ job_photos : "job_id"
    users ||--o{ job_photos : "taken_by"
    jobs ||--o| reviews : "job_id"
    users ||--o{ reviews : "customer_id"
    technician_profiles ||--o{ reviews : "technician_id"
    jobs ||--o{ complaints : "job_id"
    users ||--o{ complaints : "raised_by"
    jobs ||--o{ payments : "job_id"
    technician_profiles |o--o{ payments : "collected_by_technician_id"
    technician_profiles |o--o| wallet_accounts : "owner_id"
    technician_profiles ||--o{ payouts : "technician_id"
    users |o--o{ payouts : "approved_by"
    ledger_transactions ||--o{ ledger_entries : "transaction_id"
    wallet_accounts ||--o{ ledger_entries : "account_id"
    jobs |o--o{ ledger_entries : "job_id"
    payments ||--o{ payment_refunds : "payment_id"
    users ||--o{ payment_refunds : "recorded_by"
    payments |o--o{ ledger_entries : "payment_id"
    payouts |o--o{ ledger_entries : "payout_id"
    users |o--o{ ledger_entries : "created_by"
    coupons ||--o{ coupon_redemptions : "coupon_id"
    users ||--o{ coupon_redemptions : "user_id"
    jobs ||--o| coupon_redemptions : "job_id"
    users ||--o{ notifications : "user_id"
```

The diagram shows one edge per pair of tables. Several tables also reference users as creators, reviewers or approvers.

| Table | Purpose and invariants |
| --- | --- |
| `users` | E.164 identity, language and account lifecycle. A soft-deleted phone stays reserved. |
| `roles` | Five named roles. The permission definitions live in application code. |
| `user_roles` | One lifecycle row per user and role, with its granting actor and timestamp. |
| `otp_challenges` | HMAC of challenge-bound code, device binding, expiry, attempts and consumption. Phone and IP indexes support investigations and cleanup. |
| `devices` | User-owned client installation, platform, app version and push token. |
| `refresh_tokens` | Device-bound token HMAC, expiry, revocation and link to its replacement. |
| `audit_logs` | Append-only actor, role, IP, action, entity and before/after snapshots. |
| `service_categories` | Bilingual catalog categories with a nullable commission default. |
| `services` | Bilingual bookable problems within a category. |
| `service_prices` | Effective-dated integer rates. The visit fee is separate from the work quote. |
| `service_areas` | Active PostGIS coverage polygons. Booking checks their union at the address point. |
| `addresses` | Customer address and indexed location. At most one non-deleted default per customer. |
| `customer_profiles` | Customer notes and optional default address owned by the same user. |
| `technician_profiles` | Technician lifecycle, current indexed location, rating and commission override. |
| `technician_skills` | One row per technician/category, with verification required for dispatch. |
| `technician_documents` | Private storage references, review state and optionally four ID digits. |
| `jobs` | Booking, price and address snapshots, assignment, payment summaries and arrival milestones. |
| `technician_location_pings` | Location samples with job context. Composite key includes recorded time for future range partitioning. |
| `job_status_events` | Append-only status history, including the creation event and actor. |
| `job_dispatch_offers` | Ranked, expiring offers with one open offer per job. |
| `job_items` | Proposed work, parts and charges. Approval requires a customer decision timestamp. |
| `job_photos` | Private job evidence references with before/after/issue labels. |
| `reviews` | One review per job and a database-checked rating from one through five. |
| `complaints` | Complaint lifecycle with resolution details and a recorded refund amount field. |
| `payments` | Captured or attempted tenders, external identifiers and idempotency key. |
| `payment_refunds` | Immutable refund confirmations, with an idempotent reference per payment. |
| `payment_webhook_events` | Deduplication and processing state for future provider webhook delivery. |
| `wallet_accounts` | A single INR platform account and at most one INR account per technician. |
| `payouts` | Requested, approved, paid or failed manual payouts and their periods. |
| `ledger_transactions` | Immutable posting reference and parent of a balanced set of entries. |
| `ledger_entries` | Immutable debit/credit postings in integer paise, optionally tied to a job, payment or payout. |
| `coupons` | Basic fixed-paise coupon definitions, inactive by default. |
| `coupon_redemptions` | Records use once per customer per coupon and at most one coupon per job. |
| `notifications` | User notification inbox and delivery/read timestamps. |
| `outbox_events` | Durable topic/payload work queue with retry and processing fields. |
| `settings` | JSONB operational settings, including global commission and the support refund cap. |
| `app_config` | Public minimum app version and feature flags. |

## Financial and spatial invariants

- All monetary columns use BIGINT paise. Rate and commission columns use basis points. The `technician_balance` view sums credits less debits and returns zero for an existing empty wallet.
- A deferred PostgreSQL constraint on transaction and entry insertion requires at least two entries and equal debit and credit totals at commit. Database triggers reject UPDATE, DELETE and TRUNCATE on the ledger, audit and job status history.
- Job completion uses one unit of work for price and commission snapshots, payment state, the job event, audit and ledger. Cash completion debits the technician’s commission. Captured online completion credits the net earnings. The platform receives the corresponding opposite entry.
- Booking validates address ownership and Service/category consistency with foreign keys. It checks active coverage with `ST_Covers` and stores address coordinates with the textual snapshot. Point and polygon columns use SRID 4326 geography and GiST indexes.
- The dispatch lookup filters by active role/account and profile, verified skill, online presence and busy jobs. It orders candidates by PostGIS distance in metres from the booking snapshot. A partial unique index prevents concurrent active assignments to the same technician.
- Review ratings, one review per job, one open offer per job, positive ledger amounts, and nonnegative prices are database constraints.

Jobs track work_done_at, closed_visit_only_at, pending_outcome and cancellation_fee_paise. The locked amount is final_amount_paise. Work awaiting payment occupies the technician.

Approval codes persist job, optional item, purpose, keyed hash, expiry, attempts, consumption, recipient phone and issuer. Jobs record start_approved_via. Items record approved_via, decision_note and decided_by.

Cash settlements are immutable confirmations with technician, amount_paise, method, reference, note, recorded_by and unique idempotency_key. The balanced ledger transaction is identified by settlement:{id}.

The worker revision adds `jobs.queued_at`, `stuck_alerted_at`, `work_done_alerted_at` and `manual_dispatch_at` to track queue entry and deduplicate alerts. Automated job status events have a nullable actor. Outbox rows record exhausted deliveries in `failed_at`.

Technician profiles count pre-work releases in `release_count`. Jobs have an index on status and creation time. The open-offer expiry index includes only offers without a response. Ping retention uses the recorded-time index. Approval lookups use the existing leading job ID in the job/purpose/creation-time index. The operational index tests run EXPLAIN with sequential scans disabled to verify that each access path is available on small fixtures.
