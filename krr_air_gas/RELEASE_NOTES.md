# KRR Air Gas Middleware (KRR AIR GAS) — Release Notes

> Version shown here tracks `version.json` (the auto-update source of truth), currently **1.0.2**.
> Deployment target is **Windows** (packaged EXE via `krr_air_gas_dashboard.spec`). Linux
> source/systemd support was removed in 1.0.2.

## v1.0.2 — 2026-11  (Windows EXE — fetch accuracy, strict refs, Task Scheduler autostart)

Windows EXE deployment (`krr_air_gas_dashboard.exe`).

**Deployment / autostart:**
- **Windows auto-start is now a Scheduled Task** (`maybe_register_windows_startup` +
  `Install_AutoStart.bat`): login trigger, `RunLevel=HighestAvailable` (launches the admin EXE
  elevated with no UAC prompt), battery-safe, run-forever, restart-on-crash, single-instance.
  Replaces the old HKCU Run-key method (which couldn't elevate the admin EXE); the installer
  removes any stale Run-key entry. `Uninstall_AutoStart.bat` removes it.
- **Linux support removed** (systemd unit, `*_linux.sh`, `build_linux_release.py`, `README_LINUX.md`).

**Strict Other-Reference rule:** DC + Sales-invoice fetch now fetch ONLY vouchers whose Other
Reference field EXACTLY equals `delivery / delivary / delevery / delevary / D / C / customer /
customer pickup` — everything else (supplier, traders, blank, keyword-plus-extra-words) is skipped.

**Fixes & improvements since the Oct 20 release:**
- **Nos quantity extraction** (`tally_client.extract_nos_quantity`) now reads the main Nos, then
  the secondary Nos, then falls back to an `NN CYL` count in the item description — and guards
  against false matches like `KRR CYL 535191` (no leading count). Fixes DC lines that imported
  the wrong cylinder count (e.g. DC#4 showing 28/86/86 instead of 4/86/5).
- **Soft-delete support**: `is_deleted` column auto-migrated onto `delivery_notes`, `products`,
  `customers`, `ledgers`, `stock_items` (fixes dashboard list endpoints that 500'd on
  `no such column: is_deleted`).
- **DB browser (dashboard :8787)**: click any cell to view/copy its full value in a modal — long
  `data_json` columns are no longer truncated/unreadable.
- **Back-compat shims** in `fetch_customers.py` / `fetch_products.py` (`build_config`/`run_once`)
  so `run_loop_masters.py` and the dashboard import cleanly.
- Added a functional **test suite** (`test_middleware.py`, dev-only — not shipped) covering Nos
  extraction, product/customer parsing, DB hashing/migration, sync round-trip and dashboard
  endpoints. All 26 tests pass.

---

## v1.0.5 — 2026-06-29  (auto-start fixed for laptops/battery)

**Symptom:** Auto-start at Windows login worked while the laptop was charging (AC),
but did NOT start when unplugged (on battery).

**Cause:** The logon Scheduled Task was created with the `schtasks` CLI, which
applies the default `DisallowStartIfOnBatteries=true` ("start only on AC power").
On battery, Windows refused to start the task.

**Fix:** `maybe_register_windows_startup()` now registers the task from a task XML
with battery-safe, run-forever settings:
- `DisallowStartIfOnBatteries=false`  → starts on battery too
- `StopIfGoingOnBatteries=false`      → not killed when unplugged
- `ExecutionTimeLimit=PT0S`           → runs indefinitely (no 72-hour kill)
- `LogonTrigger` + `RunLevel=HighestAvailable` → launches elevated at every login,
  on any desktop or laptop, with no UAC prompt
The task is force-replaced (`/Create /F`), so an existing battery-restricted task
is automatically upgraded the first time this build runs.

> First run must be **Run as administrator** (needed once to create the elevated task).

---

## v1.0.4 — 2026-06-29  (auto-start on login for the admin EXE)

**Symptom:** Even after registering startup, the dashboard did not launch at login.

**Cause:** The EXE requires Administrator (`uac_admin`). Windows ignores the
`HKCU\...\Run` registry key for elevated apps (it cannot silently elevate at logon),
so the Run-key entry was silently skipped.

**Fix:** Switched auto-start from the Run key to a logon-triggered **Scheduled Task**
with highest privileges, which Windows *will* launch elevated at login.
(Battery defaults of this approach were corrected in v1.0.5.)

---

## v1.0.3 — 2026-06-29  (backup naming)

**Symptom:** After an update, the backed-up old EXE in `old_builds\` was labelled
with the *new* version number instead of the version it actually was.

**Cause:** `_apply_update_windows()` read `version.json` for the backup name, but
`_perform_update()` had already overwritten `version.json` with the new version.

**Fix:** The true old version is now passed into `_apply_update_windows()` and used
for the backup filename (e.g. updating 1.0.4→1.0.5 backs up as `..._v1.0.4.exe`).

---

## v1.0.2 — 2026-06-29  (auto-run after update + silent update)

- **Auto-run after update:** Removed `maybe_toggle_existing_instance_on_launch()`
  from startup. That single-instance "toggle" raced with the post-update relaunch
  and could shut the freshly-launched copy back down, so the middleware appeared not
  to restart after an update and had to be started manually. CO now starts exactly
  like the other middlewares.
- **Silent update:** The auto-updater launched its PowerShell helper with `-NoExit`
  and a visible window. Changed to `-WindowStyle Hidden` + `CREATE_NO_WINDOW` so the
  EXE swap runs in the background with no console window. (`_mw_ps.log` is still
  written for diagnostics.)

  > Note: this silent-update behaviour was later reverted at the client's request to
  > match the existing arasan deployment (PowerShell window visible during update).
  > The auto-run-after-update fix was kept.

---

## v1.0.1 and earlier

- Baseline auto-update mechanism (checks update server, downloads, swaps EXE,
  relaunches). Safe update: never touches `.env`, SQLite DB, `logs/`, or
  `automation_state.json`.

---

## Deployment checklist

1. Build with `BUILD_AND_DEPLOY.bat` (produces a timestamped folder + zip under `release\`).
2. Bump `version.json` **above** the version currently published on the update server,
   otherwise running clients won't pick up the new build.
3. Upload the new `krr_air_gas_dashboard.exe` to the update server as
   **category 1**, matching `version.json`.
4. For a fresh client install: unzip, edit `.env`, run the EXE once **as administrator**.

## Verify auto-start (laptop, on battery)

```
schtasks /Query /TN KRRAirGasMiddlewareDashboard /XML
```
Confirm `<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>`, then unplug,
log off and back on — the dashboard should launch automatically.
