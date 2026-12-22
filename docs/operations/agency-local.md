# Running the private Agency stack

From the main checkout in PowerShell, use the installed pilot configuration and owner registry. Never paste a token into the command or logs.

```powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'TheAgency'
$pilot = Join-Path $homeDir 'pilot'
.\scripts\start_stack.ps1 -DataDir $pilot -ConfigPath "$pilot\config.json" -ApiTokensPath "$homeDir\api-tokens.json" -OwnerBoard
```

Use `.\scripts\start_stack.ps1 -Stop` before restarting. Check that the three loopback ports are free, especially when using virtual environment launchers on Windows. The API and Butler use ports 8000 and 8001. Check `/v1/health` on both. Read tasks on 8000 and the agent roster on 8001 with the existing bearer. The core API deliberately closes the roster route. Open [Mission Control](http://127.0.0.1:47110/mission-control/) and use the existing owner pilot login. Check `/api/health` and `/api/pilot/board/topics` with the pilot credential.

The owner board switch enables private topics only. It leaves Forge projection disabled. Human workspace dispatch still requires a separately provisioned dispatcher. Live capacity and paid qualification remain gated by the [preflight](board-capacity.md).

## Worker memory

Butler binds worker memory to the authenticated owner, stored workspace and thread. Use the same thread to recall earlier work. Unbound Butler jobs cannot read or publish shared worker memories. Earlier executor-only rows are not imported because the worker ID cannot prove ownership.

## Managed Forge adapters

A repository with `.factory/adapter.yaml`, a pinned policy entry or a managed route requires an approved test recipe. Read-only adoption stays available. Review the complete manifest including build, lint and test commands. Configure the trusted Forge process with `AGENCY_FORGE_APPROVED_ADAPTERS`, a JSON object mapping absolute repository paths to approved lowercase SHA-256 values for the exact manifest bytes. Keep approvals outside the repository. Never approve a digest automatically.

The queue records the digest at admission and checks the file and policy again after claiming the job. A changed, missing, linked or unapproved adapter blocks dispatch. Re-review changes and submit a new request. The digest and test command appear in the work order. The adapter grants no release or deployment rights.
