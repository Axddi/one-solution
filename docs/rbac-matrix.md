# RBAC matrix

Each request uses one active role, verified against the database. A dash denies access.
Job access and financial fields are checked independently. Dispatchers receive operational
job data. Support sees payment state and the captured and refunded totals needed for refunds.
Technicians see their own earnings through the ledger and receive operational job data.
Users with pending or revoked roles cannot act in those roles.

| Resource | Action | customer | technician | admin_super | admin_dispatcher | admin_support |
| --- | --- | --- | --- | --- | --- | --- |
| technician | active_jobs | — | Assigned active jobs | — | — | — |
| job | list | Own | Assigned or live offer | All | All | All |
| job | accept | — | Own live offer | — | — | — |
| job | release | — | Assigned before work starts | — | — | — |
| job | waive_fee | — | — | Unpaid fee with reason | — | — |
| catalog | view | Active catalog and areas | Active catalog and areas | Active catalog and areas | Active catalog and areas | Active catalog and areas |
| device | register | Own installation | Own installation | Own installation | Own installation | Own installation |
| customer | lookup | — | — | Audited phone lookup | Audited phone lookup | Audited phone lookup |
| review | create | Own completed job | — | — | — | — |
| complaint | create | Own | Assigned | Phone bookings | Phone bookings | Phone bookings |
| technician | set_commission | — | — | All profiles | — | — |
| technician | suspend | — | — | Reason required | — | — |
| technician | set_availability | — | Own active profile | — | — | — |
| technician | send_location | — | Own active profile | — | — | — |
| job | work_done | — | Assigned job | All | — | — |
| job | close_visit_only | — | Assigned job | All | — | — |
| payment | create_online | Own | — | Phone bookings | Phone bookings | — |
| payment | record_cash | — | Assigned job | — | — | — |
| settings | edit | — | — | Validated operational settings | — | — |
| job | request_approval_code | — | Assigned job | All | All | — |
| job | approve_items_with_code | — | Assigned job | All | All | — |
| job | approve_items_override | — | — | Reason required | Reason required | — |
| job | start | — | Assigned job | — | — | — |
| job | approve_start | Own job | — | — | — | — |
| settlement | record | — | — | Any technician, up to outstanding debt | — | — |
| technician | view_balance | — | Own | All | Blocked flag and percent only | — |
| technician | list | — | — | All | Operational details | — |
| job | create | Own customer | — | Any customer | Any customer | — |
| job | view_all | — | — | All jobs | All jobs | All jobs |
| job | view_own | Own jobs | Assigned or live offer | — | — | — |
| job | reject_offer | — | Own live offer | — | — | — |
| job | assign | — | — | All jobs | All jobs | — |
| job | progress | — | Assigned jobs | All jobs | — | — |
| job | view_items | Own jobs | Assigned jobs | All | — | Billing disputes |
| job | approve_items | Own jobs | — | — | — | — |
| job | cancel | Own jobs | — | All jobs | All jobs | — |
| address | create | Own addresses | — | All | Any customer | — |
| address | view | Own addresses | — | All | — | — |
| payment | view | Own payments | — | All | — | Refund context |
| technician | view | — | Own profile | All | All profiles | — |
| technician | apply | Own pending technician profile | — | — | — | — |
| technician | approve | — | — | Other users only | — | — |
| technician | documents | — | Own documents | All | — | — |
| complaint | manage | — | — | All | — | All |
| price | edit | — | — | All | — | — |
| payout | request | — | Own wallet | Any technician | — | — |
| payout | approve | — | — | All | — | — |
| refund | issue_small | — | — | All | — | Per-job cumulative settings limit |
| refund | issue_any | — | — | All | — | — |
| ledger | view | — | Own earnings | All | — | — |
| ledger | view_all | — | — | All entries | — | — |
| audit | view | — | — | All | — | — |
| user | grant_role | — | — | Admin roles for other users only | — | — |

## Payment, approval and debt endpoints

| Endpoint | Permission |
| --- | --- |
| POST /jobs/{id}/transition (work_done) | job:work_done |
| POST /jobs/{id}/transition (closed_visit_only) | job:close_visit_only |
| POST /jobs/{id}/payments | payment:create_online |
| POST /jobs/{id}/cash-collection | payment:record_cash |
| POST /webhooks/razorpay | Valid provider signature |
| POST /jobs/{id}/approval-codes | job:request_approval_code |
| POST /jobs/{id}/items/{item_id}/approve-with-code | job:approve_items_with_code |
| POST /jobs/{id}/items/{item_id}/admin-decision | job:approve_items_override |
| POST /jobs/{id}/approve-start | job:approve_start |
| POST /jobs/{id}/start | job:start |
| POST /technicians/{id}/settlements | settlement:record |
| GET /technicians/{id}/balance | technician:view_balance |
| GET /technicians | technician:list |
| POST /jobs/{job_id}/waive-fee | job:waive_fee |
| GET /categories | catalog:view |
| GET /categories/{category_id}/services | catalog:view |
| GET /service-area/check | catalog:view |
| GET /jobs | job:list |
| POST /jobs/{job_id}/accept | job:accept |
| POST /jobs/{job_id}/release | job:release |
| GET /customers/lookup | customer:lookup |
| POST /jobs/{job_id}/review | review:create |
| POST /jobs/{job_id}/complaints | complaint:create |
| GET /complaints | complaint:manage |
| POST /technicians/apply | technician:apply |
| PUT /technicians/me/availability | technician:set_availability |
| POST /technicians/me/location | technician:send_location |
| GET /technicians/me/jobs/active | technician:active_jobs |
| POST /devices | device:register |
| DELETE /devices/{device_id} | device:register |
| PATCH /technicians/{profile_id}/commission | technician:set_commission |
| POST /technicians/{profile_id}/suspend | technician:suspend |
| POST /technicians/{profile_id}/reinstate | technician:suspend |
| PATCH /settings/{key} | settings:edit |
