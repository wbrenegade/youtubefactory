# Costs and cost guards

**Measured costs: NONE YET for real generation.** No paid AI or AI-image call was made in Phase 17 (by design: a paid generation needs
explicit approval). The local staging worker uses the fake engine, whose true provider cost is $0.00 and is recorded as such.
Per-video percentiles (P50/P90) are reported by `/api/admin/costs` only once ≥5 videos have a measured cost; until then the report
says "NOT MEASURED YET". Unknown costs are recorded as NULL and never replaced by a guess.

## Guards (fail closed; checked before EVERY paid stage — `saas/billing.py paid_work_blocked`)

| Guard | Setting | Local staging value |
|---|---|---|
| Max single-video spend (budget passed to the factory) | PLATFORM_MAX_COST_PER_VIDEO_USD | 0.75 |
| Max platform spend per day | PLATFORM_MAX_DAILY_SPEND_USD | 1.00 |
| Max total staging spend (required > 0 in staging) | PLATFORM_MAX_TOTAL_STAGING_SPEND_USD | 2.00 |
| Max paid generations per day (new videos only) | PLATFORM_MAX_PAID_GENERATIONS_PER_DAY | 25 (was 3; tripped during the drills, see below) |
| Max AI-image spend per day | PLATFORM_MAX_AI_IMAGE_SPEND_PER_DAY_USD | 0.50 |

For guards only, a job whose cost is unknown counts as the per-video maximum (and as a full day of AI-image allowance), so missing
cost data can never let spending run away. When a guard is reached the job waits ("High demand…"), no credit is consumed, and the
admin cost page shows the blocking reason. Observed on staging: with the cap at 3/day the third drill video waited in QUEUED exactly
as designed; the cap was raised to 25 for the drills because the fake engine costs nothing.

## Controlled paid generation (NOT RUN — requires your explicit approval)

Proposal: one generation on cloud or local staging with FACTORY_ENGINE=factory, OPENAI_API_KEY from the secrets manager, AI images off,
PLATFORM_MAX_COST_PER_VIDEO_USD=0.75 and PLATFORM_MAX_TOTAL_STAGING_SPEND_USD=1.00, on a non-BYRI topic, MOCK YouTube. Record the
measured provider cost from the factory spend ledger. Your local lifetime cap ($5.00, spent $3.4194) is separate and untouched.
