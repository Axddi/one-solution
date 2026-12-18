# State machines

The API returns 409 for illegal transitions. Resource access is checked before applying a transition. Job, role and payout mutation paths lock the affected rows and commit through a request-scoped database transaction.

## Job

```mermaid
stateDiagram-v2
    [*] --> requested
    requested --> awaiting_assignment
    awaiting_assignment --> offered
    offered --> awaiting_assignment
    awaiting_assignment --> assigned
    offered --> assigned
    assigned --> assigned: reassign
    assigned --> awaiting_assignment: technician releases
    en_route --> awaiting_assignment: technician releases
    arrived --> awaiting_assignment: technician releases
    assigned --> en_route
    en_route --> arrived
    arrived --> in_progress
    in_progress --> awaiting_customer_approval
    awaiting_customer_approval --> in_progress
    in_progress --> work_done
    work_done --> completed
    work_done --> in_progress: super admin reopens before capture
    arrived --> closed_visit_only: free diagnosis
    in_progress --> closed_visit_only: free diagnosis
    arrived --> work_done: bill visit or cancellation fee
    in_progress --> work_done: bill declined visit
    work_done --> closed_visit_only: visit payment confirmed or fee waived
    work_done --> cancelled: cancellation fee confirmed or waived
    requested --> cancelled
    awaiting_assignment --> cancelled
    offered --> cancelled
    assigned --> cancelled
    en_route --> cancelled
    arrived --> cancelled
    completed --> [*]
    cancelled --> [*]
```

- A super admin or dispatcher can queue, offer, assign and reassign. A live offer’s recipient can accept or decline it. Expired or withdrawn offers can return to the queue. One live offer per job is supported, with the decision window set by `dispatch_accept_seconds`.
- The assigned technician or a super admin can advance the work. The requested, assigned, accepted, en route, arrived, started, completed and cancelled timestamps remain available. Queue and offer timestamps are in status history, and detailed offer timing is stored with the offer.
- A customer can cancel their own job before work starts. Dispatchers and super admins can also cancel in those states.
- Additional items take the job into `awaiting_customer_approval`. The owning customer decides each item. Work resumes when there are no undecided items. The first start timestamp is preserved across the approval pause.
- Completion requires a matching capture for paid online jobs. The assigned technician records the exact cash collection before completion. Completion snapshots the final price, split and warranty and writes the ledger atomically.

## Technician

| From | To |
| --- | --- |
| onboarding | pending_approval |
| pending_approval | active, rejected |
| active | suspended |
| suspended | active, rejected |
| rejected | pending_approval |

The holder can submit their own pending technician profile while acting as a customer. A super admin reviews it and cannot approve their own application. Approval activates the technician membership and records the approver and time. Suspension or rejection leaves technician actions unavailable. A separate role revocation sets membership to revoked and takes an active profile offline.

## Payout

| From | To |
| --- | --- |
| requested | approved, failed |
| approved | paid, failed |
| paid, failed | Terminal |

The technician can request a payout for their own wallet. A super admin can request, approve, record payment or mark failure. Recording payment requires an external reference and sufficient ledger balance. The posting debits the technician and credits the platform. Requests, approvals, failures and payment recording are audited.

Technician start requires verified customer consent when enabled. Customer codes, customer-app decisions and noted staff overrides preserve decision provenance. For fee-bearing closures submit completed after collection; the stored outcome determines the terminal event.

Assigned technicians may release an assigned, en-route or arrived job back to awaiting assignment with a reason. A super admin may close an unpaid fee-bearing work_done job as its pending cancelled or closed_visit_only outcome by waiving the entire fee. The transition is audited and posts no ledger entries.
