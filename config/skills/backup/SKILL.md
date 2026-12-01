---
name: backup
domain: nova
description: Back up and restore NOVA and the agent setup (Claude skills, rules and settings, the notes vault, NOVA's databases, data, config and secrets) to or from an external drive or folder you name. Uses rsync for incremental, non-destructive copies and sqlite3 for consistent database copies.
when_to_use: backup to a drive, back up NOVA, sync to USB, run backup, restore from backup, restore from the drive, restore NOVA, restore skills
allowed-tools: Bash, Read, Write
---

# Backup and restore

Two modes, picked from the request: **backup** ("back up", "sync to the drive") or **restore** ("restore", "recover").

The target is a **mount point (or folder) the user names**, or one you detect and confirm. Never assume a drive name. The backup lands in `<mount point>/nova-backup/`, written by this skill's `scripts/nova-backup-run.sh`.

## What gets backed up

| Source | Destination under `nova-backup/` |
|---|---|
| `~/.claude/{skills,skills-archive,skills-quarantine,rules}/` | `claude/<same>/` |
| `~/.claude/settings.json` | `claude/settings.json` |
| The notes vault, when `[vault] dir` is set in `~/.config/nova/nova.toml` | `vault/` |
| `~/.local/share/nova/{nova.db,memory.db,auth.db}` via `sqlite3 .backup` (consistent while NOVA runs) | `nova-data/db/<name>-<timestamp>.db` |
| The rest of `~/.local/share/nova/` (no databases, no voice models, no kitchen image cache or browser profile, no `backups/`) | `nova-data/files/` |
| `~/.config/nova/` (`nova.toml`, and any env file kept there) | `nova-secrets/config/` |

> **Security note:** `nova-data/` holds NOVA's token and any Home Assistant, Tuya or LAN-password data; `nova-secrets/` holds API keys. Both are mode 0700 on the drive, but permissions only hold on a Linux filesystem (ext4, btrfs). Keep the drive encrypted or physically secure.

## BACKUP MODE

1. **Choose the target.** If the user gave a mount point, use it. Otherwise find candidates with `lsblk -J -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,HOTPLUG,TRAN,LABEL,MODEL`: partitions with `HOTPLUG=true` or `TRAN=usb` and a filesystem. None: tell the user to plug one in or name a folder, and stop. One: confirm it with the user. Several: ask which.
2. **Mount if needed:** `udisksctl mount -b /dev/<partition>`, then read the real path with `findmnt -n -o TARGET /dev/<partition>`. Remember whether you mounted it.
3. **Run the backup:** `bash ~/.claude/skills/backup/scripts/nova-backup-run.sh <mount point>`. It copies every row above, writes `.last-backup` only when every row succeeded, and prints a stats table between `---STATS---` and `---ENDSTATS---`. `BACKUP_DONE` means complete; `BACKUP_INCOMPLETE` (exit 1) means some rows failed (shown as `failed`; the rest were still copied).
4. **Unmount** only if you mounted it: `udisksctl unmount -b /dev/<partition>` (warn, never force, if busy).
5. **Report** a table of component, files and size, the timestamp, whether the drive was unmounted, and any failed row.

### Safety rules (backup)
- The script never uses `--delete` and only writes under `nova-backup/`. Never format the drive.
- Confirm the target before writing, unless the user said to be autonomous.

## RESTORE MODE

1. **Find and mount the target** as in backup. Check `ls <mount point>/nova-backup/` and show `cat <mount point>/nova-backup/.last-backup`. Missing: say "No nova-backup folder here. Is this the right drive?" and stop.
2. **Choose components.** Offer what exists on the drive:
   1. skills: **not** copied back into `~/.claude`. Restore them through NOVA so the scan runs: `uv run nova skills install --update` (from NOVA's repo) for the bundled ones, and the Skills page or `POST http://127.0.0.1:4700/api/skills/manage` (token header) for the others, reading the text from `claude/skills/` on the drive
   2. rules to `~/.claude/rules/`
   3. `settings.json` to `~/.claude/`
   4. the vault to the folder named by `[vault] dir`
   5. NOVA databases from `nova-data/db/` to `~/.local/share/nova/`
   6. NOVA data files from `nova-data/files/` to `~/.local/share/nova/`
   7. secrets and config from `nova-secrets/config/` to `~/.config/nova/`

   For secrets warn: "Restoring credentials overwrites live tokens: only on a fresh machine or if they are lost."
3. **Confirm the overwrite:** "Restoring will overwrite local files with the backup from <timestamp>. Proceed?" Never continue without a clear yes.
4. **Restore** each selected item with `rsync -a --safe-links <drive path>/ <local path>/` (no `--delete`; `--safe-links` ignores links that point outside the copied tree). Skills are never rsynced into the skills folder, so the security scan is not skipped.
   - **Databases:** list the copies (`ls -lht <mount point>/nova-backup/nova-data/db/`) and confirm which. Stop NOVA (`systemctl --user stop nova nova-runner`) after checking no run is active. Move each current database (and its `-wal` and `-shm` files) to `<name>.pre-restore`, copy the chosen copy to `~/.local/share/nova/<name>.db`, then `systemctl --user start nova nova-runner` and run `uv run nova preflight` from NOVA's repo.
5. **Unmount** if you mounted it.
6. **Report** each component as restored, merged or skipped, the `.pre-restore` paths, and the checklist for a fresh machine: clone NOVA, run `scripts/install.sh`, `uv run nova agents install` (hooks and MCP server), and enable the user services.

### Safety rules (restore)
- Always confirm before overwriting; always keep the `.pre-restore` copies.
- Never restore with `--delete`.
- Double-check destination paths before every `rsync`, and always pass `--safe-links`.
