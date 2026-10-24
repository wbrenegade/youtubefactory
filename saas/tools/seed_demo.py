"""Seed FAKE demo tenants into a development/test database (never production, never real credentials).

    APP_MODE=test DATABASE_URL=sqlite:///saas-dev.db python -m saas.tools.seed_demo
"""

from __future__ import annotations

import sys

from saas.auth import create_invite, signup
from saas.bootstrap import build_platform
from saas.config import load_settings
from saas.db import upgrade
from saas.models import Channel, Topic


def seed(platform) -> dict:
    if platform.settings.is_hosted:
        raise RuntimeError("Refusing to seed demo data (and its invite) into staging or production.")
    with platform.db.session() as s:
        code = create_invite(s, platform, created_by=None, note="demo seed", max_uses=5)
    out = {}
    for email, ws_name, channel in (("creator@example.com", "Example Creator", "Example Channel"), ("second@example.com", "Second Workspace", "Second Example Channel")):
        with platform.db.session() as s:
            res = signup(s, platform, email=email, password="demo-password-123", workspace_name=ws_name, invite_code=code)
            ch = Channel(workspace_id=res.workspace.id, youtube_channel_id=f"UCdemo{res.workspace.id[:8]}", title=channel, domain_profile="general_education",
                         status="disconnected")
            s.add(ch)
            s.add(Topic(workspace_id=res.workspace.id, title="Why is the sky blue during the day?", domain="general_education"))
            out[ws_name] = res.workspace.id
    return out


if __name__ == "__main__":
    settings = load_settings()
    if settings.is_hosted:
        print("Refusing to seed staging/production.", file=sys.stderr)
        raise SystemExit(2)
    upgrade(settings.database_url)
    print(seed(build_platform(settings)))
