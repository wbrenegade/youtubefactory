"""Stripe TEST-MODE setup for staging (products, prices, Customer Portal, webhook endpoint). NOT RUN in Phase 17 (by request).

    STRIPE_SECRET_KEY=sk_test_... python deploy/stripe/setup_test_mode.py                 # dry run: prints the plan only
    STRIPE_SECRET_KEY=sk_test_... python deploy/stripe/setup_test_mode.py --apply \
        --webhook-url https://staging.example.com/api/stripe/webhook

Safety:
  * refuses any key that is not a TEST key (sk_test_ / rk_test_) - it can never touch live mode or an existing live catalog;
  * idempotent: objects are found by lookup_key / metadata[ytf_managed]=1 before anything is created;
  * never deletes or modifies objects it did not create; prints ids and the env lines to set, never the secret key.
Portal configuration: customers may update payment methods, view invoices, cancel at period end, and switch between the three
managed prices (upgrade / downgrade with proration). Duplicate subscriptions are prevented in the app (checkout -> Manage billing).
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx

PLANS = [  # display amounts are PLACEHOLDERS for test mode only; real prices are a business decision outside this script
    {"key": "starter", "name": "YouTubeFactory Starter (TEST)", "amount": 1900},
    {"key": "creator", "name": "YouTubeFactory Creator (TEST)", "amount": 4900},
    {"key": "pro", "name": "YouTubeFactory Pro (TEST)", "amount": 9900},
]
EVENTS = ["checkout.session.completed", "customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted",
          "invoice.payment_failed", "invoice.paid"]


def flat(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}[{k}]" if prefix else k
        if isinstance(v, dict):
            out.update(flat(v, key))
        elif isinstance(v, list):
            for i, item in enumerate(v):
                if isinstance(item, dict):
                    out.update(flat(item, f"{key}[{i}]"))
                else:
                    out[f"{key}[{i}]"] = item
        else:
            out[key] = v
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--webhook-url", default="")
    ap.add_argument("--return-url", default="https://staging.example.com/app/settings/billing")
    a = ap.parse_args(argv)
    key = os.environ.get("STRIPE_SECRET_KEY", "")
    if not key.startswith(("sk_test_", "rk_test_")):
        print("Refusing: STRIPE_SECRET_KEY must be a TEST key (sk_test_/rk_test_). Live mode is never touched by this script.", file=sys.stderr)
        return 2
    plan = [f"product+monthly price '{p['name']}' lookup_key=ytf_{p['key']}_monthly" for p in PLANS]
    plan.append("billing portal configuration (cancel at period end, plan switching between the 3 managed prices, invoices, payment methods)")
    if a.webhook_url:
        plan.append(f"webhook endpoint {a.webhook_url} for {', '.join(EVENTS)}")
    if not a.apply:
        print("DRY RUN (nothing created):\n  - " + "\n  - ".join(plan))
        return 0
    c = httpx.Client(base_url="https://api.stripe.com/v1", auth=(key, ""), timeout=30)
    prices = {}
    for p in PLANS:
        lk = f"ytf_{p['key']}_monthly"
        found = c.get("/prices", params={"lookup_keys[]": lk, "limit": 1}).json().get("data") or []
        if found:
            prices[p["key"]] = found[0]["id"]
            continue
        prod = c.post("/products", data=flat({"name": p["name"], "metadata": {"ytf_managed": "1", "plan": p["key"]}})).json()
        price = c.post("/prices", data=flat({"product": prod["id"], "currency": "usd", "unit_amount": p["amount"], "recurring": {"interval": "month"},
                                             "lookup_key": lk, "metadata": {"ytf_managed": "1"}})).json()
        prices[p["key"]] = price["id"]
    products = [{"product": c.get(f"/prices/{pid}").json()["product"], "prices": [pid]} for pid in prices.values()]
    portal = c.post("/billing_portal/configurations", data=flat({
        "business_profile": {"headline": "YouTubeFactory (TEST MODE)"}, "default_return_url": a.return_url,
        "features": {"customer_update": {"enabled": True, "allowed_updates": ["email"]}, "invoice_history": {"enabled": True},
                     "payment_method_update": {"enabled": True},
                     "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
                     "subscription_update": {"enabled": True, "default_allowed_updates": ["price"], "proration_behavior": "create_prorations",
                                             "products": products}},
        "metadata": {"ytf_managed": "1"}})).json()
    print(f"portal configuration: {portal.get('id')}")
    if a.webhook_url:
        wh = c.post("/webhook_endpoints", data=flat({"url": a.webhook_url, "enabled_events": EVENTS, "metadata": {"ytf_managed": "1"}})).json()
        print(f"webhook endpoint: {wh.get('id')} (copy its signing secret from the Stripe dashboard into STRIPE_WEBHOOK_SECRET)")
    for k, pid in prices.items():
        print(f"YTF_STRIPE_PRICE_{k.upper()}={pid}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
