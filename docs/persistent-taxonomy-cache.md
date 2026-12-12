# Experimental parsed taxonomy cache

The editor already reuses parsed taxonomies in memory. An optional SQLite cache
also reuses them after the application restarts. ZIP/7z packages and local
folders remain the sources of truth. No report facts, instances or validation
outcomes are saved in this cache.

## Session memory budget

The editor keeps up to five recently used taxonomies with a combined estimated
size of 512 MiB. Set `BDE_XBRL_MEMORY_CACHE_MIB` to a nonnegative integer before
launch to change the budget. Zero disables session reuse. Invalid values use the
default. This works independently of the optional SQLite cache.

The estimate samples Python objects, including labels, tables and rules, and
counts definition arcs and dimension slots. It is recalculated when deferred
rules arrive. The least recently used entries are removed until both limits
are met. A model larger than the budget stays usable in the active document
without displacing unrelated cache entries. On a subsequent open, the editor
can restore a valid saved snapshot or load the original taxonomy again.

This budget covers retained taxonomy models only. Process memory also includes
active documents, rendering, ZIP/7z indexes and temporary parser allocations.
Memory released by Python may remain available to the process for reuse.

## Enable the pilot

In **Settings → Taxonomy cache**, pick a private, local, writable directory
in **Persistent cache folder** and restart the editor. An empty field disables
the persistent cache. **ZIP / 7z folder** changes where managed archives are
downloaded and read. Leaving it blank preserves the automatic location next
to the folder cache. Existing archives and custom URL mappings are not moved
or changed; move/copy any archives yourself before reopening if desired.

The dialog shows the active folder and flags external overrides. For scripted
launches, the environment variables `BDE_XBRL_PARSED_CACHE_DIR` and
`BDE_XBRL_ZIP_CACHE_DIR` take priority over saved folders. Use the editor's
offline setting; the pilot does not serve network-enabled loads or taxonomies
with supplementary instance-specific linkbases.

Optional environment override on macOS or Linux:

```sh
export BDE_XBRL_PARSED_CACHE_DIR="$HOME/.bde_xbrl_editor/parsed-taxonomies"
python -m bde_xbrl_editor
```

Windows PowerShell:

```powershell
$env:BDE_XBRL_PARSED_CACHE_DIR = "$env:LOCALAPPDATA\BDE XBRL Editor\parsed-taxonomies"
python -m bde_xbrl_editor
```

The editor records dependency metadata during the first offline parse.
A single bounded background writer queues the structure as soon as it is
ready. It saves the rules separately after parsing them. If you close a
workspace before rule loading completes, the next open can still use the
saved structure. Closing the application does not wait for outstanding
writes. An unfinished or skipped entry will be rebuilt on demand.
Reload bypasses the snapshot. To clear it, close the editor and delete the experimental
specified directory. Do not delete the folder cache or the regulator packages.

## Invalidation and limits

The snapshot identity includes the parser/build, the XML runtime, the cache
mode, language preferences, active catalogs, cache roots and archive revisions.
The loader revalidates the files and directories it used and replays its
recorded catalog decisions, including unresolved URLs. Catalogs and search
paths are stored once per distinct lookup context. The manifest is limited
to 8 MiB. Snapshots from earlier encodings will be rebuilt on first use.

On an interactive cache hit the editor checks ZIP directory entries without
extracting all the linkbase XML. Schemas remain available immediately.
Relationship validation restores the linkbases before reading them. The
Formula loader uses stored rules if available and restores the original
documents if it needs to parse the rules again. An archive replacement
cannot supply a deferred file from a different revision. Non-interactive
callers still receive materialized files by default.

The structure is decoded one field at a time. Repeated dimension members
share immutable objects, preserving the prefixes of both member and parent.
A changed dependency, corrupted snapshot or unsupported serialized model
falls back to the normal loader without modifying the original data.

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

## Background-write check on macOS

RESOL1 4.4, prepared ZIP/7z indexes and separate Python processes, one run per
mode (engine and first layout, excluding GUI painting):

| Mode | First table | Rules ready | Snapshot finished |
|---|---:|---:|---:|
| Cache disabled | 17.9 s | 28.8 s | — |
| First open with background writes | 19.7 s | 31.1 s | 35.9 s |
| Reopen with saved cache | 7.2 s | 8.4 s | — |

The first open still records dependency metadata to invalidate stale snapshots.
It does not wait for compression or database writes. All three runs exposed
the same 17 tables, 1,924 rule IDs, first layout shape and one unresolved URL.
