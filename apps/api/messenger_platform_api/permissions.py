"""Explicit workspace roles; owning API-key management does not imply transcript access."""
READ_MESSAGES = {"messages:read", "messages:send", "events:read"}
INBOX_READ = {"conversations:read", "contacts:read"}
INBOX_SELF_CONTROL = {"conversations:claim", "conversations:release", "conversations:takeover",
                      "conversations:resume", "conversations:status"}
INBOX_ASSIGN = {"conversations:assign"}
MANAGEMENT = {"accounts:read", "accounts:create", "accounts:connect", "keys:read", "keys:write",
              "memberships:read", "memberships:write", "webhooks:read", "webhooks:write", "usage:read"}
ROLE_ACTIONS = {
    "owner": MANAGEMENT | READ_MESSAGES | INBOX_READ | INBOX_SELF_CONTROL | INBOX_ASSIGN,
    "admin": MANAGEMENT | READ_MESSAGES | INBOX_READ | INBOX_SELF_CONTROL | INBOX_ASSIGN,
    "developer": {"accounts:read", "keys:read", "keys:write", "usage:read"},
    "supervisor": {"accounts:read"} | READ_MESSAGES | INBOX_READ | INBOX_SELF_CONTROL | INBOX_ASSIGN,
    "operator": {"accounts:read"} | READ_MESSAGES | INBOX_READ | INBOX_SELF_CONTROL,
    "billing_viewer": {"usage:read"},
}
KEY_ACTIONS = MANAGEMENT | READ_MESSAGES
BILLING_READ = {"billing:read"}
BILLING_WRITE = {"billing:write"}
# Billing belongs to the human workspace session; KEY_ACTIONS stays unchanged.
ROLE_ACTIONS["owner"] |= BILLING_READ | BILLING_WRITE
ROLE_ACTIONS["admin"] |= BILLING_READ
ROLE_ACTIONS["billing_viewer"] |= BILLING_READ
INBOX_PRIVATE_READ_WRITE = {"inbox:read", "inbox:write"}
for _role in ("owner", "admin", "supervisor", "operator"):
    ROLE_ACTIONS[_role] |= INBOX_PRIVATE_READ_WRITE
for _role in ("owner", "admin", "supervisor"):
    ROLE_ACTIONS[_role] |= {"inbox:manage"}


def membership_can(member, action, account_id=None):
    return (member is not None and member["revoked_at"] is None
            and action in ROLE_ACTIONS.get(member["role"], set())
            and (account_id is None or member["all_accounts"] or account_id in member["account_ids"]))
