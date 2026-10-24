# Dependencies: lock strategy and audit (2026-10-22)

**Strategy.** Direct requirements stay range-pinned in `requirements*.txt` (shared with the desktop app). The SaaS image installs
with `-c deploy/requirements-saas.lock.txt`: exact versions frozen from the environment that passed the test suite (`pip freeze`,
Windows-only packages removed). CI installs with the same constraints. Next step (not done): hashes via `pip-compile --generate-hashes`
and `pip install --require-hashes` once a Linux lock is generated inside the build image. Frontend: `package-lock.json` + `npm ci`.

**pip-audit** (requirements.txt + requirements-saas.txt + ui/backend/requirements.txt): **1 package affected — Pillow 12.3.0,
35 advisories, all fixed in 13.0.0.** Not upgraded in Phase 17: `requirements.txt` pins `Pillow<13` for the desktop render pipeline
(thumbnails, visual QC) and a major upgrade needs the render regression suite and a visual check first. In the SaaS, Pillow parses
customer-uploaded images → **must be upgraded before production** (release blocker, see PHASE17_REPORT open findings).

**npm audit --omit=dev**: 2 moderate — react-router / react-router-dom 6.x (open redirect via backslash in navigate/Link; SSR
hydration issue not used here). Fixed upstream only in 7.x (major). Mitigated in code: the only user-controlled navigation (login
`next`) now goes through `safeNext()` (same-site `/app/...` paths only; 10 attack cases verified). Upgrade to v7 tracked as a follow-up.

**Secret scan** (`deploy/ci/secret_scan.py`): 445 files, 0 findings after adding `ui/backend/data/` to `.gitignore` (the desktop
app's runtime folder, which includes a browser test profile) and marking deliberately fake test values.


## Phase 18 update (2026-10-23) — both advisories resolved
* **Pillow 12.3.0 → 13.0.0** (`requirements.txt` now `Pillow>=13.0,<14.0`; lock `pillow==13.0.0`; desktop `.venv` upgraded during a
  paused-automation restart window). Evidence: deterministic golden set (`deploy/ci/image_golden.py`, 6 renders × 5 frames + thumbnail
  = 36 images from existing fixture/brake render inputs, read-only). Pillow 12 vs 12: 36/36 identical (renders are deterministic).
  Pillow 12 vs 13: 33/36 identical; 3 brake frames with licensed-photo media scenes differ by at most 1/255 on ~0.5 % of pixels
  (0 pixels > 8/255) — resampling rounding, not visible. Live `.venv` after the upgrade vs the validated 13 set: 36/36 identical.
  Full suite on Pillow 13 in an isolated venv: 816 tests OK (7 skipped). pip-audit now: **No known vulnerabilities found**.
* **react-router-dom 6.28 → 7.18.4.** Only declarative APIs are used and every route target is absolute (no relative links), so v7's
  relative-splat change cannot apply. Trial build in a scratch copy, then browser smoke test of the v7 build: local Control Center
  pages with live data (home, automation, project, channels, dashboard, catch-all) and SaaS client-side navigation — no console errors.
  npm audit (prod and all): **0 vulnerabilities**. The local app's served bundle changed (main-yIVZaLXF.js) and was verified live.
