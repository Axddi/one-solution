"""Role permissions and their generated documentation."""

SUPER = "admin_super"
DISPATCH = "admin_dispatcher"
SUPPORT = "admin_support"
CUSTOMER = "customer"
TECH = "technician"
ADMINS = (SUPER, DISPATCH, SUPPORT)
ROLES = (CUSTOMER, TECH, *ADMINS)

PERMISSIONS: dict[str, dict[str, str]] = {
    "job:work_done": {TECH: "Assigned job", SUPER: "All"},
    "job:close_visit_only": {TECH: "Assigned job", SUPER: "All"},
    "payment:create_online": {CUSTOMER: "Own", SUPER: "Phone bookings", DISPATCH: "Phone bookings"},
    "payment:record_cash": {TECH: "Assigned job"},
    "settings:edit": {SUPER: "Validated operational settings"},
    "job:request_approval_code": {TECH:"Assigned job", DISPATCH:"All", SUPER:"All"},
    "job:approve_items_with_code": {TECH:"Assigned job", DISPATCH:"All", SUPER:"All"},
    "job:approve_items_override": {DISPATCH:"Reason required", SUPER:"Reason required"},
    "job:start": {TECH:"Assigned job"},
    "job:approve_start": {CUSTOMER:"Own job"},
    "settlement:record": {SUPER:"Any technician, up to outstanding debt"},
    "technician:view_balance": {TECH:"Own", SUPER:"All", DISPATCH:"Blocked flag and percent only"},
    "technician:list": {SUPER:"All", DISPATCH:"Operational details"},
    "job:create": {CUSTOMER: "Own customer", SUPER: "Any customer", DISPATCH: "Any customer"},
    "job:view_all": dict.fromkeys(ADMINS, "All jobs"),
    "job:view_own": {CUSTOMER: "Own jobs", TECH: "Assigned or live offer"},
    "job:reject_offer": {TECH: "Own live offer"},
    "job:assign": {SUPER: "All jobs", DISPATCH: "All jobs"},
    "job:progress": {TECH: "Assigned jobs", SUPER: "All jobs"},
    "job:view_items": {CUSTOMER: "Own jobs", TECH: "Assigned jobs", SUPER: "All"},
    "job:approve_items": {CUSTOMER: "Own jobs"},
    "job:cancel": {CUSTOMER: "Own jobs", SUPER: "All jobs", DISPATCH: "All jobs"},
    "address:create": {CUSTOMER: "Own addresses", SUPER: "All", DISPATCH: "Any customer"},
    "address:view": {CUSTOMER: "Own addresses", SUPER: "All"},
    "payment:view": {CUSTOMER: "Own payments", SUPER: "All", SUPPORT: "Refund context"},
    "technician:view": {TECH: "Own profile", SUPER: "All", DISPATCH: "All profiles"},
    "technician:apply": {CUSTOMER: "Own pending technician profile"},
    "technician:approve": {SUPER: "Other users only"},
    "technician:documents": {TECH: "Own documents", SUPER: "All"},
    "complaint:manage": {SUPER: "All", SUPPORT: "All"},
    "price:edit": {SUPER: "All"},
    "payout:request": {TECH: "Own wallet", SUPER: "Any technician"},
    "payout:approve": {SUPER: "All"},
    "refund:issue_small": {SUPPORT: "Per-job cumulative settings limit", SUPER: "All"},
    "refund:issue_any": {SUPER: "All"},
    "ledger:view": {TECH: "Own earnings", SUPER: "All"},
    "ledger:view_all": {SUPER: "All entries"},
    "audit:view": {SUPER: "All"},
    "user:grant_role": {SUPER: "Admin roles for other users only"},
}


def matrix_markdown() -> str:
    lines = [
        "# RBAC matrix", "",
        "Each request uses one active role, verified against the database. A dash denies access.",
        "Job access and financial fields are checked independently. Dispatchers receive operational",
        "job data. Support sees payment state and the captured and refunded totals needed for refunds.",
        "Technicians see their own earnings through the ledger and receive operational job data.",
        "Users with pending or revoked roles cannot act in those roles.", "",
        "| Resource | Action | " + " | ".join(ROLES) + " |",
        "| " + " | ".join(["---"] * (len(ROLES) + 2)) + " |",
    ]
    for permission, rules in PERMISSIONS.items():
        resource, action = permission.split(":")
        lines.append("| " + " | ".join(
            [resource, action, *(rules.get(role, "—") for role in ROLES)]
        ) + " |")
    lines.extend([
        "", "## Payment, approval and debt endpoints", "",
        "| Endpoint | Permission |", "| --- | --- |",
        "| POST /jobs/{id}/transition (work_done) | job:work_done |",
        "| POST /jobs/{id}/transition (closed_visit_only) | job:close_visit_only |",
        "| POST /jobs/{id}/payments | payment:create_online |",
        "| POST /jobs/{id}/cash-collection | payment:record_cash |",
        "| POST /webhooks/razorpay | Valid provider signature |",
        "| POST /jobs/{id}/approval-codes | job:request_approval_code |",
        "| POST /jobs/{id}/items/{item_id}/approve-with-code | job:approve_items_with_code |",
        "| POST /jobs/{id}/items/{item_id}/admin-decision | job:approve_items_override |",
        "| POST /jobs/{id}/approve-start | job:approve_start |",
        "| POST /jobs/{id}/start | job:start |",
        "| POST /technicians/{id}/settlements | settlement:record |",
        "| GET /technicians/{id}/balance | technician:view_balance |",
        "| GET /technicians | technician:list |",
        "| PATCH /settings/{key} | settings:edit |",
    ])
    return "\n".join(lines) + "\n"
