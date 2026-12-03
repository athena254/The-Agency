# Bring-your-own PAK catalog (optional)

Agency does **not** need a PAK catalog to start. Nothing loads one at boot, and no agents are installed automatically.

To preview someone else's catalog:

```bash
forge pak-sync --repo /path/to/their/catalog
```

Or set it once for your environment:

```bash
# .env (never committed)
AGENCY_PAK_CATALOG=/path/to/your/catalog
```

Then:

```bash
forge pak-sync
```

With no `--repo` and no `AGENCY_PAK_CATALOG`, the command prints "not configured; nothing to do" and exits successfully.

The catalog format is a plain repository of Markdown agent files with YAML frontmatter (`name`, `description`, optional `color`, `emoji`, `vibe`, `version`), grouped into division directories. A `divisions.json` may list allowed division names.

`pak-sync` is read-only. It builds a preview plan and installs nothing. Applying a plan still needs a named human decision and is not wired into startup.
