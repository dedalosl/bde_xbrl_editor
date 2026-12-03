# Experimental parsed taxonomy cache

The editor already reuses parsed taxonomies in memory. An optional SQLite cache
also reuses them after the application restarts. ZIP/7z packages and local
folders remain the sources of truth. No report facts, instances or validation
outcomes are saved in this cache.

## Enable the pilot

Set `BDE_XBRL_PARSED_CACHE_DIR` to a private, local, writable directory before
starting the editor. Without this variable the current behavior is unchanged.
Use the editor's offline setting; the pilot does not serve network-enabled
loads or taxonomies with supplementary instance-specific linkbases.

macOS or Linux:

```sh
export BDE_XBRL_PARSED_CACHE_DIR="$HOME/.bde_xbrl_editor/parsed-taxonomies"
python -m bde_xbrl_editor
```

Windows PowerShell:

```powershell
$env:BDE_XBRL_PARSED_CACHE_DIR = "$env:LOCALAPPDATA\BDE XBRL Editor\parsed-taxonomies"
python -m bde_xbrl_editor
```

The structural model is saved after the first offline parse. Validation rules
are saved separately after their background load completes, so a warm open
does not have to read both representations before displaying a table. The
first open can take longer because it also writes the snapshot. Reload bypasses
the snapshot. To clear it, close the editor and delete the experimental
specified directory. Do not delete the folder cache or the regulator packages.

## Invalidation and limits

The snapshot identity includes the parser/build, the XML runtime, the cache
mode, language preferences, active catalogs, cache roots and archive revisions.
The loader revalidates the files and directories it used and replays its
recorded catalog decisions, including unresolved URLs. This also rematerializes
ZIP files needed by renderers and validators in the new session. A changed
dependency, corrupted snapshot or unsupported serialized model falls back to
the normal loader without modifying the original data.

The cache uses a data-only encoding, not pickle. It keeps at most eight entries
and 256 MiB of live snapshot payload, pruning the least recently used entries.
Limits are for this cache, not for ZIP/7z indexes or taxonomy source folders.

## What to measure

Compare separate processes with identical source packages and the same prepared
7z indexes. For each taxonomy, time from entry resolution to the first computed
table and to the fully loaded rules. Record the initial cache-write overhead,
warm process peak RSS and snapshot size. Verify table IDs, cell coordinates,
rule IDs, skipped references and sample validation results. A warm load still
has to resolve the entry point, revalidate sources and compute the selected
table; it does not eliminate all ZIP I/O.

## Pilot results

Cloud Linux with Python 3.13, fresh processes and prepared ZIP/7z indexes.
Times include resolving the entry point and computing the first table layout;
they do not include GUI painting.

| Taxonomy | First table, normal → warm | Rules ready, normal → warm | Rule count |
|---|---:|---:|---:|
| RESOL1 4.4 | 29.5 s → 12.5 s | 51.8 s → 14.9 s | 1,924 |
| FINREP individual, March 2026 | 79.5 s → 21.1 s | 93.5 s → 22.8 s | 1,747 |

These are pilot samples, not performance guarantees. Warm RESOL1 peak process
RSS was 749 MiB versus 1,589 MiB without the snapshot; warm FINREP was
1,295 MiB versus 1,375 MiB. The first RESOL1 run with snapshot writes enabled
took about 33 s to first table and 60 s to all rules. ZIP entry resolution alone
still took about six seconds on this machine.
