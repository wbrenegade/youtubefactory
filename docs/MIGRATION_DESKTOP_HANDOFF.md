# YouTubeFactory migration: laptop → renegade-ai-pc

Status as of 2026-10-24 20:40 PT. No secrets in this file.

## Where things are

| | Laptop (LAPTOP-MNV0K9U6) | Desktop (renegade-ai-pc, 192.168.1.202) |
|---|---|---|
| Project | `C:\Users\niels\Documents\YouTubeFactory` (frozen, kept for rollback) | `C:\Users\niels\YouTubeFactory` (production) |
| Compatibility junction | — | `C:\Users\niels\Documents\YouTubeFactory` → `C:\Users\niels\YouTubeFactory` |
| Backend | stopped | `127.0.0.1:8765`, started by the task below |
| Start-up task "YouTubeFactory Control Center" | **Disabled** | Enabled, starts when you sign in, minimized, no wake timer |
| BYRI profile | enabled, **paused** | enabled, **resumed** 2026-10-24 21:28 PT; first run Sun 25 Oct 09:00 PT |
| Backup | `D:\YTF_Migration\20261024_laptop_final` | `C:\Users\niels\YTF-runtime\snapshots\` |

The junction exists because the visual engine and render reports store absolute paths (107 files, including the brake and Wi-Fi render reports that publishing reads). With the junction, those paths resolve on the desktop and no accepted project file had to change. Do not delete it while those projects are unpublished.

Desktop-only additions:
- `C:\Users\niels\YTF-runtime\bin\libfribidi-0.dll`, on the user PATH. It turns on Pillow's Raqm text layout, matching the laptop, where the same DLL comes from `D:\tesseract`.
- Python 3.13.15, ffmpeg 7.0 (Gyan), Git 2.56.0.3 and Node 20.20.2, all installed with winget.
- User environment variables: `OPENAI_API_KEY`, `YOUTUBE_API_KEY`, `YTF_MAX_SPEND_USD`.

## Verified

- **Transfer:** 9,692 files and 3,783,817,478 bytes, every SHA-256 identical to the laptop manifest. After the unexpected shutdown, only `jobs.json` had been rewritten, with identical content.
- **SQLite:** `integrity_check` returns ok on `automation.db` and `analytics.db`. `automation.db` is byte-identical to the laptop copy: 1 profile, 10 slots, 1,523 events. WAL files were preserved.
- **Packages:** the `.venv` `pip freeze` is identical to the laptop's (91 packages), and `pip check` is clean.
- **Secrets:** `secrets\`, `.env`, `youtube_publish.json` and `credentials_profiles.json` are restricted to niels, SYSTEM and Administrators. Git still ignores them.
- **Tests:** full suite 828 OK, 7 skipped (the Postgres and S3 tests, which need their test services).
- **Backend:** healthy, holds the production lock, and receives PATH, ffmpeg, Raqm and the API environment variables (checked in the same task context it runs in).
- **Data:** queue, projects, budgets and gates match the laptop.
  - Spend: $3.4194 of the $5.00 cap.
  - All automation gates off; publishing is private and manual.
  - Brake and Wi-Fi are accepted and unpublished; I3 is queued.
- **Smoke test ($0):** qwen2.5:7b via Ollama ran at 100% GPU, JSON reply in 7 s. A fixture render (Kokoro TTS, ffmpeg) passed QC. The spend ledger was unchanged.
- **Render fidelity:** golden-image comparison is 36/36 pixel-identical between laptop and desktop, including the real brake project.
- **Laptop access:** an SSH tunnel to the UI works.
- **Reboot test (2026-10-24):** the controlled reboot booted at 20:50:15. After you signed in at about 21:08 (no automatic login), Ollama started at 21:08:20 and Task Scheduler started the Factory at 21:08:40.
  - Backend healthy on 127.0.0.1 only, holding the production lock.
  - BYRI still paused; slots unchanged (1 FAILED, 9 PLANNED); no new events.
  - SQLite integrity ok on a fresh snapshot.
  - PATH, ffmpeg, Raqm and the API environment variables are present in the task context.
  - Firewall rule, sleep setting and the junction are unchanged.
  - The laptop is still disabled.

## Start / stop (DESKTOP)

- **Start:** sign in to Windows. The task starts the backend minimized. To start it manually:
  `Start-ScheduledTask -TaskName "YouTubeFactory Control Center"`, or double-click `C:\Users\niels\YouTubeFactory\Start YouTubeFactory.bat`.
- **Open the UI on the desktop:** http://127.0.0.1:8765
- **Pause production:** UI → Automation → Pause. This is reversible with Resume.
- **Stop the backend:** first pause, and check that no job is running. Then:
  `Get-CimInstance Win32_Process | ? { $_.CommandLine -match 'YouTubeFactory\\ui\\backend\\launcher.py' } | % { Stop-Process -Id $_.ProcessId }`
- **Sign-in requirement:** the Factory task and Ollama both start only after you sign in. There is no automatic Windows login. After a reboot, sign in once, through Chrome Remote Desktop or locally; you can lock the screen afterwards and both keep running.
- **Sleep:** sleep and hibernate on AC are already set to Never.

## Controlling it from the laptop

1. **Chrome Remote Desktop:** open the desktop and use http://127.0.0.1:8765 in its browser. This always works.
2. **SSH tunnel:** works only while sshd is running on the desktop. The Windows sshd service is currently broken; the foreground `sshd.exe -D -e` doesn't survive a reboot.
   - LAPTOP: `ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 renegade-ai-pc`, then open http://127.0.0.1:8765 on the laptop.
   - Never start the laptop backend while the tunnel is open, because they share port 8765.

SSH is key-only, uses the dedicated key `~/.ssh/ytf_desktop_ed25519`, and pins the host key. The firewall rule `YTF-Laptop-SSH` allows TCP 22 only from 192.168.1.253, on the Private profile. If the laptop's IP changes, SSH stops working; it never becomes more open. Reserve the IP in your router's DHCP settings, which is not port forwarding.

## Only one installation may run production

- The laptop task is disabled, its BYRI profile is paused, and its backend is stopped.
- Do **not** re-enable the laptop task or resume the laptop profile while the desktop is enabled.
- The runtime lock only protects against two copies on the same machine.

## Rollback (to the laptop)

1. DESKTOP: UI → Automation → Pause BYRI. Wait for any job to finish, then stop the backend (see above). `Disable-ScheduledTask -TaskName "YouTubeFactory Control Center"`.
2. Copy back desktop state created after the migration, so you don't lose new work:
   - `ui\backend\data\*.db*` and `jobs.json` (with the backend stopped);
   - `queue\`, `projects\`, `videos\`, `audio\`, `thumbnails\`, `logs\llm_spend.json`;
   - copy over SSH or with an encrypted archive.

   If nothing ran on the desktop, skip this: the laptop copy is already current.
3. LAPTOP: `Enable-ScheduledTask -TaskName "YouTubeFactory Control Center"`, then `Start-ScheduledTask -TaskName "YouTubeFactory Control Center"`.
4. Check the slots in the laptop UI, then Resume BYRI.
5. Desktop-only items you can remove at any time: the junction (`rmdir C:\Users\niels\Documents\YouTubeFactory`), `C:\Users\niels\YTF-runtime`, the firewall rule `YTF-Laptop-SSH`, and the installed tools.

Pristine pre-migration copy: `D:\YTF_Migration\20261024_laptop_final\app` (manifest `manifest_source.tsv`). SQLite backup-API copies are in `...\sqlite\`.

## Findings / follow-ups

- The Windows `sshd` service fails to start; only the foreground mode works. Repair is out of scope for the migration.
- A test rewrites the live `ui/backend/data/jobs.json` instead of a temp copy. The content is unchanged, but this is a test-isolation gap.
- Laptop renders depended on the incidental `D:\tesseract` FriBiDi DLL on PATH. Consider pinning that dependency explicitly.
- The visual engine and render reports write absolute paths; relative paths would make future moves junction-free.

## Changes after the migration

**2026-10-25: new profile setting "Auto-Resolve Research Conflicts"** (`gates.auto_resolve_research_conflicts`).
- **Off (default):** when research finds two claims that conflict, the project waits at `researching` for a human. The slot reason now says so.
- **On (Assisted or Full Automation):** every unresolved pair is written to the project's `conflict_resolutions.json` as `resolved_excluded` for **both** claims (reviewer "YouTubeFactory Automation", `"auto": true`). Research is then rechecked, and neither claim can reach the script. MANUAL mode always forces it off.
- **Unaffected:** script review, visual review, render acceptance and publishing approval.
- **Where to set it:** Control Center → Automation → edit profile → Review & Approval step.
- **Code:** `ui/backend/automation.py` (`auto_resolve_research_conflicts`, called from `_advance_slot`); UI in `AutomationPage.tsx`; tests in `tests/test_research_conflict_gate.py`. Full suite: 834 OK.
- **Deployed** to the desktop on 2026-10-25 at 17:32 PT; BYRI was paused for the restart and then resumed.
- **Rollback:** pre-change files are in `C:\Users\niels\YTF-runtime\backups\before_conflict_gate_20261025_173104`. Copy them back, then restart the backend as described in Start / stop.

**2026-10-25: BYRI budgets raised (user-approved):** $1.50 per video, $1.50/day, $3.00/week.
- The lifetime limit is now `YTF_MAX_SPEND_USD=15`, set as a User environment variable on the desktop. It overrides the `0` in `.env`.
- The old $0.75 per-video cap left the script stage only $0.45, but the multipass script needs about $0.73–$0.83 of headroom in the worst case.
- The car-clicks project alone got $2.00 because two failed script tries had used part of its budget.

**2026-10-25: `factory.py set-section` fix.**
- **Problem:** it only accepted the Phase 3.1 procedure labels (none / key_off / engine_running). So it rejected any section written by the automotive_diagnostic writer that contains `professional_test`, `spec_check`, etc.
- **Fix:** it now validates against the labels of the project's own writer mode (`writer_setup(...).ctx.procedures`). Legacy projects keep the frozen list.
- **Code:** `scripts/youtube_factory/phase3/workflow.py`; tests in `tests/test_set_section_procedures.py`. Full suite: 838 OK.
- **Deployed:** 2026-10-25 at 19:28 PT. Backup: `C:\Users\niels\YTF-runtime\backups\before_set_section_fix_20261025_192659`.
- **Same gap remains in `factory.py repair`:** `phase3/repair.py` still checks the old list. That's the paid repair command, which wasn't changed.
