# RBAC matrix

Each request uses one active role, verified against the database. A dash denies access.
Job access and financial fields are checked independently. Dispatchers receive operational
job data. Support sees payment state and the captured and refunded totals needed for refunds.
Technicians see their own earnings through the ledger and receive operational job data.
Users with pending or revoked roles cannot act in those roles.

| Resource | Action | customer | technician | admin_super | admin_dispatcher | admin_support |
| --- | --- | --- | --- | --- | --- | --- |
| job | create | Own customer | — | Any customer | Any customer | — |
| job | view_all | — | — | All jobs | All jobs | All jobs |
| job | view_own | Own jobs | Assigned or live offer | — | — | — |
| job | reject_offer | — | Own live offer | — | — | — |
| job | assign | — | — | All jobs | All jobs | — |
| job | progress | — | Assigned jobs | All jobs | — | — |
| job | view_items | Own jobs | Assigned jobs | All | — | — |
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
