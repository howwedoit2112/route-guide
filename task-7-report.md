# Task 7 report — Windows service loop + NAS mirror

Branch `server-v1`, base HEAD `1364069` (Tasks 1-6 closed, 89 tests green).
Single commit: `feat: windows service loop + NAS mirror`.

## A. `server/app/nas_mirror.py` — mirror core

| piece | line |
|---|---|
| `mirror_now(db_path, photos_dir, target) -> dict`, top-level `try/except Exception` → never raises | `nas_mirror.py:160` |
| own SQLite connection, `busy_timeout=5000`, `VACUUM INTO` | `nas_mirror.py:101` |
| rotation, newest 30 (`KEEP_SNAPSHOTS = 30`) | `nas_mirror.py:85`, const `:39` |
| photo copy (new/changed only, skips `mapthumbs/`, tolerates missing dirs) | `nas_mirror.py:115` |
| `last-mirror.json` incl. the mapthumbs exclusion note | `nas_mirror.py:49`, written `:198` |
| snapshot name: `route-guide-YYYYMMDDThhmmssffffffZ.db` (microseconds; `-NNN` fallback) | `nas_mirror.py:70` |

Failure path writes the manifest too (when the target is writable at all); an unwritable
target returns `{"ok": false, "error": "NotADirectoryError: ..."}` — verified by test 2.

## B. Sentinel prerequisite

`check_sentinel(target)` (`nas_mirror.py:225`) writes a random token under the target, reads it
back, deletes it. Wired at `main.py:160-176`: on failure the mirror thread is **not** started,
`MirrorState.record_sentinel_failure` is called (`nas_mirror.py:289`) so `/api/health` returns
`mirror:"error"`, and `main.py:170` logs the target + reason (path stays in the log, not the
payload). Production run: sentinel passed, so the thread started.

## C. Debounced thread

`MirrorState.start` / `_loop` (`nas_mirror.py:332`, `:365`): 5 s poll, fires 30 s after the last
observed change to `route-guide.db`, `route-guide.db-wal` or the photos dir — the `-wal` file is
included because connections run WAL mode and the main file's mtime only moves at checkpoint.
Started from `create_app`'s lifespan unless `ROUTE_GUIDE_MIRROR` is unset/`off`
(`main.py:142`, `:152`, `:160`); stopped on shutdown (`nas_mirror.py:347`).

## D. `/api/health` mirror enum

`main.py:219` returns `{"ok": true, "mirror": <enum>, "mirror_age_s": <int|null>}` only.
Enum logic `nas_mirror.py:313` (`ok` / `stale` >24 h / `error` / `null` when enabled but never
mirrored, or disabled). Age `:324`. No path, no exception text — pinned by test 4.

## E. `POST /api/backup` (admin)

`main.py:713`; `require_admin` (401 anon / 403 driver, both asserted in test 4), forces
`mirror_now` against the configured target, updates the state, returns the dict verbatim.

## F. Tests — `server/tests/test_nas_mirror.py`

All five locked names verbatim; everything under `tmp_path`:

| test | line |
|---|---|
| `test_mirror_writes_snapshot_and_manifest` | `:54` |
| `test_mirror_failure_recorded_not_raised` | `:107` |
| `test_mirror_keeps_30_snapshots` | `:130` |
| `test_health_mirror_enum` | `:170` |
| `test_db_defaults_agree` | `:240` |

Test 4 also covers sentinel-failure → `error`, `/api/backup` auth (401/403) and a forced tmp
run that clears a recorded failure. Suite: **94 passed** (89 existing + 5), 1 pre-existing
warning. Tests never touch the NAS or the production DB (`ROUTE_GUIDE_MIRROR=off` in conftest;
the enum test passes an explicit `mirror_target=` under `tmp_path`).

## G. Step 4b carry-forward (mandatory)

- `main.py:31` `DEFAULT_DB_PATH = HERE.parent / "data" / "route-guide.db"` → same file as
  `manage.py:28` (`server/data/route-guide.db`), absolute.
- `main.py:737` module-level app now uses `DEFAULT_DB_PATH` instead of the old inline
  `HERE / "data"` string (second copy of the bug).
- `route-guide.cmd` pins `ROUTE_GUIDE_DB=D:\AISHIT\hermesworkspace\projects\route-guide\server\data\route-guide.db`.
- `ROUTE_GUIDE_PHOTOS` checked: `photos.DEFAULT_ROOT` is module-relative
  (`photos.py:38`), so it is not cwd-dependent and needed no pin (documented in the README).

## H. Service files (outside the repo, by design)

- `C:\Users\Derek\bin\route-guide.cmd` — clears `PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV`, pins
  `ROUTE_GUIDE_DB` + `ROUTE_GUIDE_MIRROR`, absolute log dir, `:loop` →
  `.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9125 --forwarded-allow-ips "127.0.0.1"` → `timeout /t 5` → `goto loop`.
- `C:\Users\Derek\bin\route-guide.vbs` — `WScript.Shell.Run …, 0, False` (hidden).
- Startup `route-guide.lnk` → `wscript.exe "C:\Users\Derek\bin\route-guide.vbs"` (created via
  `WScript.Shell` COM, no elevation).
- `scripts/install-schtasks.ps1` (in repo) — `RouteGuide-Server`, ONSTART + 30 s, SYSTEM,
  absolute log path, `wscript` action. **Written, not run.**

## I. Verification (real, on PC1)

| check | result |
|---|---|
| 9125 free before launch | yes; 9120 = fuel-log PID 27836 (untouched) |
| launch via `wscript` (.vbs, hidden) | health 200 after ~2 s |
| health with mirror enum present | `{"ok":true,"mirror":null,"mirror_age_s":null}` (enabled, no run yet) |
| kill python child (PID 8020) → loop revives | new PID 25412, health 200 in **0.8 s** |
| `POST /api/backup` with piped `print-session derek` token | 200 `{"ok":true,"error":null,"snapshot":"route-guide-20261210T010040194621Z.db","photos_copied":0,"photos_total":0}` |
| NAS read-back (`ls //192.168.50.28/AI/route-guide/backup/`) | `route-guide-20261210T010040194621Z.db`, 61440 bytes |
| NAS manifest read back | `ok:true`, `keep_snapshots:30`, `mapthumbs:"… deliberately NOT mirrored …"` |
| snapshot contents | `601-13`; locations 9, stops 9, users 1 |
| health after mirror | `{"ok":true,"mirror":"ok","mirror_age_s":4}` |
| `schtasks /Query /TN RouteGuide-Server` | **not found** (installer not run — Derek's step) |

## J. Mutants (scratch, restore-from-copy + sha256 verified each time)

| mutant | test | result | restore sha |
|---|---|---|---|
| (a) rotation disabled (`doomed = []`) | `test_mirror_keeps_30_snapshots` | **KILLED** (1 failed) | MATCH |
| (b) `mirror_now` re-raises on unwritable target | `test_mirror_failure_recorded_not_raised` | **KILLED** (1 failed) | MATCH |
| (c) health payload carries `state.last_error` (UNC + exception) | `test_health_mirror_enum` | **KILLED** (1 failed) | MATCH |
| (d) `DEFAULT_DB_PATH = HERE / "data"` (Task 6 bug restored) | `test_db_defaults_agree` | **KILLED** (1 failed) | MATCH |

Regression after restore: 94 passed.

## K. README

`README.md:134` "Service (Windows, 127.0.0.1:9125)" — start/stop/restart (kill the cmd parent,
not python), two-python trap, 9120 warning; `:187` "NAS mirror (the two-place rule)" — mirror
path, rotation, enum semantics, `POST /api/backup`, mapthumbs-not-mirrored, sentinel behavior,
honest caveats (logon-only startup, SYSTEM share caveat, unbounded log, ~1 s restart gap) and
the elevated install command.

## Production DB content identity

| metric | before | after |
|---|---|---|
| routes | 1 (`601-13`) | 1 (`601-13`) |
| locations | 9 | 9 |
| stops | 9 | 9 |
| users | 1 (`derek`, admin) | 1 (`derek`, admin) |
| photos | 0 | 0 |
| sessions | 0 | 2 (two `print-session` calls for the backup verification) |
| file sha256 | `b7c43712…9c0a7` | `e38a2c6e…04961` |

The sha change is WAL checkpoint + the two session rows; no route/location/stop/user content
changed.

## Deviations / notes

1. `create_app(db_path)` kept, gained an optional `mirror_target=` kwarg so the enum test can
   point at `tmp_path` without touching the NAS. Default behavior unchanged (env-driven).
2. Snapshot timestamps include microseconds (plan: "compact-sortable"), which keeps 32
   same-second runs distinct without a sleep; a `-NNN` suffix is the fallback guard.
3. Restart gap measured ~0.8-1 s, not 5 s: `timeout /t 5` returns immediately when the hidden
   launcher has no console stdin. Command left exactly as specified; documented in the README
   (a crash loop spins, log is unbounded — rotation is phase 2).
4. Photo deletions are not propagated to the mirror (backup keeps history) — documented.
5. `task-7-report.md` (this file) is committed although the plan's file list omits it.
6. Service was left running; `RouteGuide-Server` scheduled task intentionally not created.
