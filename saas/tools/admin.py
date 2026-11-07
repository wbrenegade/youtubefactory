"""Operator CLI for a deployed SaaS environment (run inside the web or worker container).

    python -m saas.tools.admin create-invite --note "first admin"     # prints the code ONCE (only its hash is stored)
    python -m saas.tools.admin list-invites
    python -m saas.tools.admin revoke-invite <invite-id>
    python -m saas.tools.admin pause-scheduler | resume-scheduler
    python -m saas.tools.admin grant-plan --email you@example.com --plan pro   # no Stripe billing; webhooks leave it alone
    python -m saas.tools.admin remove-grant --email you@example.com
    python -m saas.tools.admin grant-addon --email you@example.com --addon cartoons   # add-on without Stripe
    python -m saas.tools.admin remove-addon-grant --email you@example.com --addon cartoons

No invite is ever created automatically by deployment; an operator runs create-invite deliberately.
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import select

from saas.auth import create_invite, revoke_invite
from saas.bootstrap import build_platform
from saas.models import Invite
from saas.platform import audit


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="saas.tools.admin")
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("create-invite")
    c.add_argument("--note", default="")
    c.add_argument("--max-uses", type=int, default=1)
    c.add_argument("--days", type=int, default=7)
    sp.add_parser("list-invites")
    r = sp.add_parser("revoke-invite")
    r.add_argument("invite_id")
    sp.add_parser("pause-scheduler")
    sp.add_parser("resume-scheduler")
    u = sp.add_parser("approve-user", help="activate a waitlisted (pending approval) account, e.g. the operator's own first login")
    u.add_argument("--email", required=True)
    d = sp.add_parser("delete-account", help="operator removal of a beta/test account: its workspace is purged NOW (staging only)")
    d.add_argument("--email", required=True)
    d.add_argument("--confirm", action="store_true")
    g = sp.add_parser("grant-plan", help="give the account's own workspace a plan without Stripe (operator accounts)")
    g.add_argument("--email", required=True)
    g.add_argument("--plan", required=True)
    rg = sp.add_parser("remove-grant", help="end a grant-plan; Stripe (or the free trial) decides the plan again")
    rg.add_argument("--email", required=True)
    ga = sp.add_parser("grant-addon", help="switch an add-on (e.g. cartoons) on for the account's own workspace without Stripe")
    ga.add_argument("--email", required=True)
    ga.add_argument("--addon", required=True)
    ra = sp.add_parser("remove-addon-grant", help="end a grant-addon; Stripe decides the add-on again")
    ra.add_argument("--email", required=True)
    ra.add_argument("--addon", required=True)
    a = ap.parse_args(argv)
    import os

    os.environ.setdefault("STORAGE_PRIVACY_CHECK", "0")   # an operator command does not need to re-probe the bucket
    platform = build_platform()
    with platform.db.session() as s:
        if a.cmd == "create-invite":
            code = create_invite(s, platform, created_by=None, note=a.note, max_uses=max(1, min(a.max_uses, 100)), days=max(1, min(a.days, 30)))
            audit(s, "admin.invite_created", details={"note": a.note, "max_uses": a.max_uses, "via": "cli"})
            print(json.dumps({"code": code, "note": "Shown once. Only its hash is stored."}))
        elif a.cmd == "list-invites":
            print(json.dumps([{"id": i.id, "note": i.note, "uses": i.uses, "maxUses": i.max_uses, "expiresAt": str(i.expires_at), "revoked": i.revoked_at is not None}
                              for i in s.scalars(select(Invite).order_by(Invite.created_at.desc()))], indent=1))
        elif a.cmd == "delete-account":
            from saas.account import operator_delete_account

            try:
                out = operator_delete_account(s, platform, a.email, confirm=a.confirm)
            except PermissionError as exc:
                print(f"Refusing: {exc}", file=sys.stderr)
                return 2
            print(json.dumps(out))
        elif a.cmd == "approve-user":
            from saas.models import User

            user = s.scalar(select(User).where(User.email == a.email.strip().lower()))
            if user is None or user.status != "pending_approval":
                print("Refusing: no account with that email is waiting for approval.", file=sys.stderr)
                return 2
            user.status = "active"
            audit(s, "admin.user_approved", target_type="user", target_id=user.id, details={"via": "cli"})
            print(json.dumps({"id": user.id, "status": user.status}))
        elif a.cmd in ("grant-addon", "remove-addon-grant"):
            from saas.billing import grant_addon, remove_addon_grant
            from saas.models import User, WorkspaceMembership

            user = s.scalar(select(User).where(User.email == a.email.strip().lower()))
            ws = None if user is None else s.scalar(select(WorkspaceMembership.workspace_id).where(
                WorkspaceMembership.user_id == user.id, WorkspaceMembership.role == "owner"))
            if ws is None:
                print("Refusing: no account with that email owns a workspace.", file=sys.stderr)
                return 2
            if a.cmd == "remove-addon-grant":
                print(json.dumps({"workspace": ws, "addon": a.addon, "grantRemoved": remove_addon_grant(s, platform, ws, a.addon)}))
            else:
                try:
                    row = grant_addon(s, platform, ws, a.addon)
                except ValueError as exc:
                    print(f"Refusing: {exc}", file=sys.stderr)
                    return 2
                print(json.dumps({"workspace": ws, "addon": row.addon_key, "status": row.status, "granted": row.granted}))
        elif a.cmd in ("grant-plan", "remove-grant"):
            from saas.billing import grant_plan, remove_grant
            from saas.models import User, WorkspaceMembership

            user = s.scalar(select(User).where(User.email == a.email.strip().lower()))
            ws = None if user is None else s.scalar(select(WorkspaceMembership.workspace_id).where(
                WorkspaceMembership.user_id == user.id, WorkspaceMembership.role == "owner"))
            if ws is None:
                print("Refusing: no account with that email owns a workspace.", file=sys.stderr)
                return 2
            if a.cmd == "remove-grant":
                print(json.dumps({"workspace": ws, "grantRemoved": remove_grant(s, platform, ws)}))
            else:
                try:
                    sub = grant_plan(s, platform, ws, a.plan)
                except ValueError as exc:
                    print(f"Refusing: {exc}", file=sys.stderr)
                    return 2
                print(json.dumps({"workspace": ws, "plan": sub.plan_key, "status": sub.status}))
        elif a.cmd == "revoke-invite":
            inv = revoke_invite(s, platform, a.invite_id, None)
            print(json.dumps({"id": inv.id, "revokedAt": str(inv.revoked_at)}))
        else:
            platform.set_setting(s, "scheduler_paused", a.cmd == "pause-scheduler", None)
            audit(s, f"admin.{a.cmd.replace('-', '_')}", details={"via": "cli"})
            print(json.dumps({"schedulerPaused": a.cmd == "pause-scheduler"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
