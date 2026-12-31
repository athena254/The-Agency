# Single-host storage migration, 2026-12-30

## Draft
Compare merging tables, linking checkout data, and configuring existing SQLite stores.
A merge changes transaction and isolation boundaries. A directory link also redirects
tracked files. Use the existing per-store path options and keep Pilot separate.

## Final plan
1. Treat the databases opened by the supervised live checkout as authoritative.
   Preserve other checkouts and home copies for separate review. No record imports.
2. Test one installation-level switch for API, Butler and Telegram. Keep Pilot,
   workers and development environments isolated. Preserve memory Markdown.
3. Pause an idle stack. Require no remaining writers. Use SQLite backup, integrity
   checks, table counts and hashes for the operational, Pilot and worker databases.
4. Restore operational data into a private sibling of pilot, enable disk audit and
   evidence, restart with the original settings and inspect actual file handles,
   health, task totals and Telegram offset. Take a fresh verified backup.
5. On failure before new writes, stop the stack and disable the switch to use the
   untouched live checkout. After new writes, preserve and reconcile both sides
   before rollback. Never restore over a running store.

References include https://sqlite.org/backup.html and https://sqlite.org/wal.html.

## Deployment record

The owner stack now uses the presence of central-storage.enabled beside the pilot
directory to select the operational directory in the same installation. The
start_stack.ps1 launcher calls scripts/stack_storage.py for API, Butler and Telegram.
Pilot continues to receive its isolated directory. Worker files remain in the
installation root. Telegram checks the pinned src and tests trees before startup.
Keep these launcher scripts together on future deployments. Standalone CLI and
development runs retain their own defaults.

Before and after manifests are in %LOCALAPPDATA%\TheAgency\storage-cutover-20261230.
The paused backup captured 29 SQLite files. The restored operational copy passed
table counts, SHA-256 and integrity checks. The post-start backup has 31 databases
including new audit and evidence files. All 265 memory Markdown hashes and the
Telegram poll state matched. Factory events increased from 115 to 135. No table
counts fell. The final supervisor reported five running services, zero retries
and all six watchdog checks passed. The original live checkout data remains
untouched as a pre-migration source. Its data will become stale.

Separate main checkout primary keys absent from live include 561 tasks, 2,049
skill versions, 2,899 prompt versions, 8 blueprint versions and 13,472 graph nodes.
These counts measure identifiers only. Do not replay or auto-import them.

## Repeat a snapshot

Use an access-restricted backup parent and a new destination. Pause the stack
first for a single point across stores. Online backups are consistent per file.
The backup excludes credentials and configuration. Keep those separately.

~~~powershell
$installation = Join-Path $env:LOCALAPPDATA 'TheAgency'
$destination = Join-Path $installation ('storage-cutover-20261230/snapshot-' + (Get-Date -Format yyyyMMdd-HHmmss))
python scripts/backup_stack_storage.py $installation $destination
~~~

For recovery, pause the stack and verify no writers. Verify manifest hashes
and integrity in fresh directories before switching. Never overwrite a newer
database or mix old WAL files with restored data. Disabling the marker returns
to checkout defaults, which are stale after cutover. Preserve newer writes first.
