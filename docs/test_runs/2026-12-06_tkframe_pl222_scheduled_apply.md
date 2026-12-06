# PL-222: scheduled auto-apply restarts the API (tkframe, 2026-12-06)

**Result: pass.** Fix in `4c98c79` (`run_scheduled_check()` applies with `apply_update_and_restart("schedule")`).

## Setup
- tkframe on `dev`, updated to `4c98c79` from the dashboard (Apply Now): "Update applied via dashboard — restarting API"
  14:25:46, API up 14:25:47 MST, scheduler started 14:25:50 with "Next update check scheduled for 2026-12-06T14:27:00".
- Schedule: daily 14:27, auto-check and auto-apply on (saved by Matt in the dashboard).
- Update for the scheduler to find: `588dc4e` (this file's stub), pushed to `origin dev` at 14:26:38.

## Log (`~/.wanderwall/logs/wanderwall.log`, MST)
```
14:26:59 Running scheduled update check
14:27:00 Update available on branch 'dev': remote commit 588dc4e
14:27:00 Auto-apply enabled — running git pull
14:27:01 git pull succeeded: Updating 4c98c79..588dc4e
14:27:01 Update applied via schedule — restarting API
14:27:01 Auto-apply succeeded
14:27:01 Next update check scheduled for 2026-12-07T14:27:00
14:27:05 Update scheduler started
14:27:05 Next update check scheduled for 2026-12-07T14:27:00
```

## Checks after (14:27:19)
- `wanderwall-api` ActiveEnterTimestamp 14:27:03 MST (was 14:25:47): restarted onto the new code.
- HEAD `588dc4e`; `/version` 5.1.0; `/health` 200.
- No loop: the restarted scheduler's next check is tomorrow 14:27, not straight away.

## Not covered
- A production frame's monthly run (kframe, 2nd at 03:30) reaches this only after the fix is on `main`.
- Found on the way (not part of PL-222): saving a new schedule doesn't wake a scheduler that is already sleeping
  (tkframe 14:17: schedule saved for 14:20, scheduler asleep since 13:44:53 with auto-check off, next wake ~14:44).
