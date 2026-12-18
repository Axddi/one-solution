# Decisions and launch inputs

| Decision | Alternatives | Reason |
| --- | --- | --- |
| Use UUIDv4 and one global, gap-tolerant job number sequence with a UTC year prefix. | UUIDv7, annual sequences | Standard-library UUIDs and one database sequence avoid a dependency and year-boundary locking. |
| Use CHECK-constrained text and restrictive foreign keys. Soft-delete only users and addresses. | PostgreSQL enums, cascading deletes | Status changes can use ordinary constraint migrations. Financial and operational history keeps its references. |
| Store geography points and polygons at SRID 4326. Include recorded time in the location-ping primary key. | Planar geometry, pre-created time partitions | Geographic predicates match booking and distance needs. Partition creation can follow measured ping volume. |
| The initial coverage polygon is a central Delhi placeholder. | Assume exact coverage or omit validation | The seed demonstrates real rejection behavior without claiming an operating territory. Replace it with the actual boundary before launch. |
| Seed sample rates with a separate visit fee. Keep past rates in effective-dated rows and snapshot both on booking. | Overwrite rates or include the visit fee in the work quote | An explicit split makes old quotes auditable. Immediate edits lock the service row. |
| Resolve commission from technician override, category default, then settings. Zero is a valid override. Round half up once per job. | Float rates or cumulative rounding during the job | Basis points and integer arithmetic preserve exact paise. |
| Model technician payable/receivable as credits less debits. Cash commission debits the technician and online net earnings credit the technician. | Mutable wallet totals or a full general ledger | Equal and opposite postings answer what each technician owes or is owed with a small settlement ledger. |
| Complete an online job against a single matching captured payment. Cash completion requires an explicit technician collection. | Post receivables for unpaid online jobs or accept split captures | A technician payable is backed by a matching collection. Split tender is represented in the schema and would need its own reconciliation flow. |
| Refund and payout APIs record already-executed transfers with references. A support refund cap applies cumulatively to the completed job’s capture, default 50,000 paise. | Provider-triggered refunds or per-call limit | Entries reflect actual settlement and splitting a refund cannot bypass support permissions. Partial refunds reverse the proportional commission and earnings with cumulative rounding. |
| Require explicit customer approval for every incremental line item. Charge approved items in addition to the visit fee and booking quote. | Auto-charge labour or repeated shop quotes | The owner approves what changes the bill. A pause preserves the first start time. |
| Require a verified category skill and a live technician role for offers. Use straight-line geographic distance and one open offer per job. | Travel time, stale-location thresholds, concurrent offers | This avoids routing integration. Calibrate freshness and acceptance thresholds from operations data. |
| Store only an optional last four digits for Aadhaar and other ID numbers. Use private object keys, and accept only redacted Aadhaar files when document ingestion is implemented. | Store encrypted full ID numbers or public links | The marketplace can review a document without storing the full Aadhaar number. |
| OTP hashes use a keyed HMAC tied to the challenge. Verification locks the row, expires after five minutes and allows five attempts. Redis permits five requests per phone and twenty per IP per ten minutes. | Provider-side verification or storing unkeyed code hashes | A database dump cannot be used to enumerate the six-digit codes without the key. Redis handles concurrent issuance limits. |
| Bind refresh tokens to an installation UUID. Rotation revokes the old token. Logout revokes the presented refresh token, and an already issued access token expires within 15 minutes. | Per-request access-token revocation lookup | A short window keeps JWT verification small while roles and user status are still checked on every request. |
| Use environment-configured demo numbers only in development, test or review environments. Reserve the bootstrap super admin for regular OTP delivery. | Universal reviewer code or production demo mode | The demo provider remains opt-in and production delivery needs a configured real provider. |
| Bootstrap one super admin with the seed command. Staff may register a customer identity and book for them without signing in as that customer. | Pre-seed customer credentials or share staff identities | Customer phone verification remains independent of staff booking. |
| Keep private storage, payments and push behind interfaces. | Integrate providers in this foundation | Local infrastructure needs only PostGIS and Redis. |

## Review before launch

Confirm city coverage, sample prices, how the visit fee is quoted, refund cap, warranty policy and location freshness. Confirm job-start OTP UX and assisted booking identity verification. Define production database roles, reverse-proxy client IP handling, provider settlement workflows and retention rules before onboarding real users.

## Round 2 payment flow

Fee-bearing cancellations and declined quotes enter work_done with a pending terminal outcome. Free closures end immediately. This uses one payment and settlement path for all charges. Only ordinary work_done jobs can reopen. Reopening invalidates pending orders. Retried orders use the same idempotency key. Dispatchers receive order identifiers only. Live order creation remains unavailable. Configure WEBHOOK_SECRET for signed capture notifications.

Completion tests now explicitly lock the bill and collect cash before completion. Event history must also contain work_done. The original exact-paise and balancing assertions remain in force.

Customer app start consent uses POST /jobs/{id}/approve-start once arrived. A technician then starts work. Admin-super retains the existing privileged progress transition. New completion fixtures explicitly arrange customer-app consent. Approval issuance serializes on the job and counts persisted challenges in a rolling ten-minute window, preserving limits across restarts. Console SMS delivery runs only in development and test.

A negative technician balance is money owed to the platform. Exactly reaching the limit permits assignment. A super admin can select a blocked technician with a recorded reason, subject to all other eligibility conditions. Percentage utilization is rounded down for display. Debt warning events are generated on postings crossing the runtime threshold, with the technician profile locked to serialize posting and assignment. Settings edits do not retroactively emit warnings.

### Worker delivery and dispatch

Each automatic dispatch considers previously unoffered technicians. The fifth unsuccessful offer leaves the job queued for staff. Queue alerts use time since entering the queue. Unpaid work alerts use time since work was marked done and notify super admins. Each alert marker persists for the lifetime of the job. Workers record automated status changes with a null actor instead of attributing them to a staff account.

Outbox delivery is at least once. Providers receive the event UUID for deduplication if delivery succeeds before a worker loses its transaction. Five unsuccessful deliveries mark an event failed, with exponential retry delays between attempts.

### Fee waiver and operational endpoints

Only super admins may waive an outstanding cancellation or diagnosis fee before capture. The waiver zeroes the final amount, fee, commission and technician earnings. It makes no ledger posting because neither party received funds or incurred a debt. The status event and audit retain the reason and the original amount. Pending orders are invalidated.

Job lists use UUID keyset pagination. Staff lookup and location submissions each allow 30 requests per acting user per minute. Dispatcher catalog responses omit monetary amounts. Manual releases return to the queue for staff review.

Job numbers derive their calendar year from PostgreSQL's Asia/Kolkata timezone rules. This keeps the same year boundary on hosts with and without local timezone data. The booking timestamp remains UTC.
