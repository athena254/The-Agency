# The Agency — desktop packaging

One supervised app, one executable: `Agency.exe` supervises the API
(:8000), Butler (:8001) and the pilot (:47110, pilot UI + Mission Control)
as a single application. The prototype e2e fixture (:8300) is a test
fixture and is **not** part of the packaged app.

| Item | Value |
|---|---|
| App / publisher | The Agency / Danny Dis |
| Version | 0.3.6 (see `pyproject.toml`) |
| Executable | `Agency.exe` (64-bit, PyInstaller onedir) |
| Installer | `dist-installer\Setup_TheAgency_v0.3.6.exe` (Inno Setup, LZMA2) |
| Install dir | `{autopf}\The Agency` (admin, per-machine) |
| Runtime data | `%LOCALAPPDATA%\TheAgency\` — never under `Program Files` |

**No API key is baked into the app or the installer.** The frozen app ships
only an empty-key `.env` template; your key is written on *this* machine at
first run (below). Re-running the installer/upgrades never touches it.

## Build

Prerequisites on the build machine: Python 3.12 x64 venv at `.venv`
(PyInstaller is installed into it automatically if missing; `uv` preferred,
pip fallback), and optionally Inno Setup 6
(`winget install --id JRSoftware.InnoSetup -e`).

```powershell
# Full build: frozen app + installer (if ISCC is found)
powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1

# Debug build: console-enabled exe (visible logs, Ctrl+C) instead of windowed
powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1 -Console

# Frozen folder only, no installer compile
powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1 -SkipInstaller

# Bundle the VC++ runtime into the installer
powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1 `
  -VcRedistPath C:\path\to\vc_redist.x64.exe
```

Outputs under `dist-installer\`: `Agency\Agency.exe` (+ `_internal\`) and,
when Inno Setup is available, `Setup_TheAgency_v0.3.6.exe`. The script
slims `__pycache__`/`.pdb` files (dist-info metadata is kept).

Why onedir, not onefile: the supervisor re-execs itself per service
(`Agency.exe --serve api|butler|pilot`); onefile would re-extract on every
spawn. Why PyInstaller, not Nuitka: this codebase leans on lazy/dynamic
imports (pilot, factory, uvicorn protocol auto-selection), which
PyInstaller collects reliably today; Nuitka remains a possible future
size optimization once the import graph is proven static.

If Inno Setup truly cannot be obtained, the script still produces the
runnable frozen folder and says so loudly — it never fakes an installer.
Compile manually any time with:

```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" packaging\AgencySetup.iss
```

VC++ redist: if `packaging\vendor\vc_redist.x64.exe` exists at compile time
it is bundled and installed silently; if absent the installer still builds
(with a warning) and simply skips that step. Download:
<https://aka.ms/vs/17/release/vc_redist.x64.exe>

## Install & first run

Run `Setup_TheAgency_v0.3.6.exe`, accept the admin prompt, optionally tick
the desktop shortcut, optionally launch at the end. Start Menu →
**The Agency** launches the supervised app and opens the pilot UI at
<http://127.0.0.1:47110/pilot> (Mission Control: `/mission-control`).

First run (no `%LOCALAPPDATA%\TheAgency\.env`):

1. The supervisor creates `.env` from a built-in template pre-filled with
   the Vercel AI Gateway preset (`AGENCY_LLM_PROVIDER=openai`,
   `AGENCY_LLM_BASE_URL=https://ai-gateway.vercel.sh/v1`,
   `AGENCY_LLM_MODEL=meta/muse-ember-1.1`, empty `AGENCY_LLM_API_KEY=`).
2. If you launched from a console, it hidden-prompts for the key
   (`getpass`) and writes it into that `.env` only. Windowed launches have
   no console to prompt in: edit `%LOCALAPPDATA%\TheAgency\.env`, set
   `AGENCY_LLM_API_KEY=...`, then launch again.
3. With no usable key the supervisor **refuses to start** (exit 2) with the
   exact file to edit — the pilot launcher rejects an empty key, so nothing
   half-started is left behind.

> **Preset time limit:** the template preset model
> (`meta/muse-ember-1.1` via Vercel AI Gateway) is **free until
> 2026-12-15**; after that date Vercel bills requests (or stops serving
> them if billing isn't enabled). The same note is in the template's
> comments. Change provider/model/base URL/key in `.env` at any time;
> restart The Agency to apply.

## Where data lives

Everything mutable lives under `%LOCALAPPDATA%\TheAgency\`
(override: `AGENCY_APP_HOME` env or `--home`):

| Path | Contents |
|---|---|
| `.env` | Your config + API key (created from template on first run) |
| `data\*.db` | Tasks, audit, evidence, memory, prompts, skills, factory DBs |
| `pilot\` | Pilot state: `config.json` (generated from `.env` each launch), `owner.token`, pilot/quota/audit DBs — ACL-hardened private |
| `logs\supervisor.log`, `logs\api.log`, `logs\butler.log`, `logs\pilot.log` | Per-service logs (captured stdout/stderr) |
| `pids\*.pid` | Child process ids while running |

In a dev checkout (not frozen), `python -m agency.desktop_app` uses the
repo root as home when repo `.env`/`data/` exist — except pilot state,
which the pilot launcher forbids inside the repo tree; it defaults to
`%LOCALAPPDATA%\TheAgency\pilot` (`--pilot-data-dir` /
`AGENCY_PILOT_DATA_DIR` to override).

## Uninstall & upgrades

Uninstall (Settings → Apps, or `unins000.exe`) removes the application
directory under `Program Files` only. Your data under
`%LOCALAPPDATA%\TheAgency\` — including the `.env` with your key — is
**kept**; delete that folder manually for a full wipe. Upgrading is just
running a newer Setup over the old install; data carries over untouched.

## Supervisor flags (testing / troubleshooting)

```
Agency.exe [--home DIR] [--pilot-data-dir DIR]
           [--api-port N] [--butler-port N] [--pilot-port N]
           [--no-browser] [--no-prompt] [--startup-timeout SECONDS]
```

Ports also resolve from `AGENCY_API_PORT` / `AGENCY_BUTLER_PORT` /
`AGENCY_PILOT_PORT` in `.env`. `--serve api|butler|pilot ...` is the
internal re-exec interface for children — not for direct use.

## Troubleshooting

- **"port(s) already in use"** — another Agency (or anything else) holds
  8000/8001/47110. Stop it, or launch with alternate ports, e.g.
  `Agency.exe --api-port 18000 --butler-port 18001 --pilot-port 47210 --no-browser`.
- **A service failed to become healthy** — read its log:
  `%LOCALAPPDATA%\TheAgency\logs\<service>.log` (supervisor summary in
  `supervisor.log`). The supervisor stops the remaining services and exits
  non-zero; nothing is left half-running (children also sit in a Windows
  Job Object, so they cannot outlive a killed supervisor).
- **No key configured** — set `AGENCY_LLM_API_KEY` in
  `%LOCALAPPDATA%\TheAgency\.env` (see "first run" above). Never put the
  key anywhere else; it's read only from there (and your environment).
- **Telegram (opt-in) refuses to start** — `--telegram-service` /
  `AGENCY_TELEGRAM_SERVICE=1` requires BOTH `TELEGRAM_BOT_TOKEN` and a
  non-empty `TELEGRAM_ALLOWED_USER_IDS` (comma/space-separated numeric IDs)
  in `.env`; the supervisor exits 2 naming the missing variable (never its
  value). An empty allowlist would leave the bot open to everyone.
- **Windowed exe shows nothing** — expected: it's a `--windowed` build.
  Use the logs above, or rebuild with `-Console` for a debug exe, or run
  `python -m agency.desktop_app` from the venv in dev.
- **Stopping** — Ctrl+C in the console build, or end the task. Children
  receive a graceful signal first (10s), then terminate, then kill; pid
  files are cleaned up on the graceful path.
- **Pilot refuses to start (`owner_pilot: ...`)** — the pilot is strict by
  design (private ACLs, isolated data dir, non-empty key). Check
  `logs\pilot.log`; make sure `--home`/`--pilot-data-dir` is not inside the
  repo/install tree and that you didn't drop extra files into `pilot\`.
