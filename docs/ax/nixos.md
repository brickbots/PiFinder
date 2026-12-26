# NixOS — architecture notes

Companion to [`nixos/CONTEXT.md`](./nixos/CONTEXT.md): how the pieces named there actually move. Sections are added as they're worked through; today it covers where the files come from and the on-device download.

## Where the files come from: Attic, the differ and the pack cache

A PiFinder never builds. It downloads each store path from a binary cache, or it rebuilds the path from an older path and a patch. Four places serve the files:

| Place | What it holds | Who writes it | Decision |
|---|---|---|---|
| **Attic**, `cache.pifinder.io` | Our own system paths: kernel, Python packages, `cedar-detect-server`, the system itself | CI, with `attic push` | [ADR 0037](../adr/0037-nixos-builds-cache-and-update-channels.md) |
| **cache.nixos.org** | All other nixpkgs paths. `attic push` skips them. | NixOS | |
| **The differ**, `deltas.pifinder.io` | Patches between an old and a new version of a path | The differ itself, on request | [ADR 0036](../adr/0036-delta-updates-on-demand-differ.md) |
| **The pack cache**, S3 bucket `pifinder-packs` | The data packs and their shards | CI, with `nix copy` | [ADR 0040](../adr/0040-data-packs.md) |

The server is a small VPS. It runs Attic, the differ and Caddy. The code and the NixOS modules of both services are in [mrosseel/pifinder-server](https://github.com/mrosseel/pifinder-server).

A device names itself in the `User-Agent` of its requests, so the server logs can count upgrades and tell a device from a CI runner. The text has no device identifier.

| Request | `User-Agent` ends with | Set in |
|---|---|---|
| An upgrade: Nix and the Python requests of the upgrade service | `PiFinder/<version>`, the version that the device upgrades from | `nixos_upgrade.identify_requests` |
| The first-boot download of a migration | `PiFinder/migration` | `nix.settings.user-agent-suffix` in `nixos/device.nix` |
| Each other Nix request of a device | `PiFinder` | `nix.settings.user-agent-suffix` in `nixos/services.nix` |

Nix sends the same text to `cache.nixos.org`. The version is not in `nix.conf`, because a build does not know its own label: two labels can name one store path.

The `User-Agent` shows that an upgrade starts. It does not show how the upgrade ends. A device with **Reports** set to Upgrades or Full sends a report ([ADR 0057](../adr/0057-upgrade-result-report-is-opt-in.md)):

```mermaid
sequenceDiagram
    participant App as App (Software Upd)
    participant Up as pifinder-upgrade
    participant Rep as pifinder-upgrade-report
    participant D as differ
    App->>Up: config.json with "reports": "upgrades" or "full"
    Note over Up: store the report again at each step
    alt The upgrade stops before the reboot
        Up->>Rep: systemctl start (failed, no-space, unavailable, unreachable)
    else The device reboots
        Note over Rep: after the boot watchdog (ok, rolled-back, interrupted)
    end
    opt "full", and failed, no-space or rolled-back
        Rep->>D: POST /update-diagnostics (the diagnostics record)
    end
    Rep->>D: POST /update-result
```

Each upgrade has one file in `/var/lib/pifinder/upgrade-reports/`. The file stays until the differ takes the report. `pifinder-upgrade-report.service` starts at each boot while a file is there, and tries 4 times, 10 minutes apart. With Reports set to Off, it deletes the files.

```mermaid
flowchart LR
    subgraph CI[GitHub Actions]
        build[nix build]
    end
    subgraph server[Server: VPS]
        caddy[Caddy]
        attic[atticd<br/>SQLite index]
        differ[pifinder-differ<br/>NAR cache, patches]
    end
    subgraph aws[AWS S3, us-west-1]
        chunks[(pifinder-nix-cache<br/>private: Attic chunks)]
        packs[(pifinder-packs<br/>public: pack cache)]
    end
    nixos[(cache.nixos.org)]
    pi[PiFinder]

    build -- "attic push: system paths" --> caddy --> attic
    build -- "nix copy: packs" --> packs
    attic <--> chunks
    differ -- "reads the index, fetches NARs" --> attic
    differ -- "fetches NARs" --> nixos
    differ -- "fetches shards one time" --> packs
    pi -- "system paths" --> caddy
    pi -- "patches" --> caddy
    caddy --> differ
    pi -- "nixpkgs paths" --> nixos
    pi -- "packs, directly" --> packs
```

### Attic

Attic stores each NAR as chunks of about 64 KiB in the private bucket `pifinder-nix-cache`, and keeps each chunk once. So many similar system builds use little storage, and a CI upload holds only new chunks. Attic has two caches: `pifinder` (CI, PR and beta builds, garbage-collected after 90 days) and `pifinder-release` (stable releases, kept for ever).

The Nix client on the Pi asks for whole NARs. Attic fetches the chunks of a NAR from S3, joins them and sends the NAR. So each byte that a Pi downloads from Attic is also a byte that the server fetches from S3. That is acceptable for system updates, which are small after the differ. It is not acceptable for 4 GB of data packs for each device, so the packs are not in Attic.

### The differ

A small source change gives new store paths with almost the same bytes. The differ sends only the difference. Before `nix build`, the device does these steps (`python/PiFinder/delta_updates.py`):

```mermaid
sequenceDiagram
    participant Pi as PiFinder
    participant D as differ
    participant C as Attic, cache.nixos.org or pack cache
    Pi->>D: POST /update-start (target, running system)
    D->>C: closure of the target
    D-->>Pi: session token, closure with NAR sizes
    Note over Pi: missing paths = closure minus local store
    Pi->>D: POST /deltas (each missing path, old paths of the same name)
    D->>C: fetch the old and the new NAR (first request only)
    Note over D: zstd --patch-from, keep the patch
    D-->>Pi: patch URL, NAR hash
    Pi->>D: GET /blobs/(base)_(target).zst
    Note over Pi: old NAR + patch = new NAR, check the hash
    Pi->>C: signed narinfo of the target
    Note over Pi: local file cache: rebuilt NARs + signed narinfos
    Pi->>C: nix build: the local file cache first, then the caches
```

- **The differ is not trusted for content.** Nix checks each rebuilt NAR against the signed narinfo from the real cache, the same as a normal download.
- **Each failure falls back to a normal download** of that path: the server is down, a patch is bad, the disk is full, or the session budget is used.
- **The session budget** comes from the size of the target closure. A session can name only a target that is in Attic or in the pack cache.
- **Bases:** the device names old paths with the same name from any kept generation. For a shard, it names the old shard of the same name.
- The differ keeps each patch. The second device gets the same patch at once.

### The pack cache

The data packs are in the public bucket `pifinder-packs`, a plain Nix binary cache signed with the key `pifinder-packs-1`. The device has it as its last substituter, so a pack downloads from S3 directly and the server sees no pack data. For a changed shard, the differ fetches the old and the new shard from the bucket one time and keeps the patch. The device gets the patch from the differ and the rest of the pack from the bucket.

```mermaid
flowchart LR
    ci[CI] -- "nix copy (new packs only)" --> packs[(S3 pifinder-packs)]
    packs -- "full shard (new pack)" --> pi[PiFinder]
    packs -- "old and new shard, one time" --> differ[differ]
    differ -- "patch (changed shard)" --> pi
```

## Installing a version (download, availability, progress)

Installing any version works the same way whether it's a channel pick, a rollback, or the first-boot download during the move to NixOS: the device **downloads** the files that make up that version from the cache and switches to them. It never rebuilds anything — if a file is missing from the cache, the install stops rather than compiling it.

### One up-front query, two jobs

When a version is chosen, the device makes a single request to the cache for that version's complete set of files and each file's download size. From the answer it gets:

- **The download size, up front.** Drop the files already on the device, add up the sizes of the rest — a fixed total in megabytes, known before the download starts.
- **Whether the version is still there.** If the cache can't return the full set, the version has been removed: stop immediately with "no longer available" instead of failing partway through. Only **unstable** versions can reach this state; **stable** and **beta** are kept forever (see [`nixos/CONTEXT.md`](./nixos/CONTEXT.md) and [ADR 0037](../adr/0037-nixos-builds-cache-and-update-channels.md)). The check happens at the moment a version is picked, so browsing the list costs nothing.

### Progress

The bar is **size-based**: megabytes downloaded out of the up-front total, advancing each time a file finishes (its known size is added to the running total). Because the total is fixed from the start, the bar is honest from the first moment.

This replaces the earlier behaviour, which counted files against a total that itself grew as the download proceeded — so early percentages were meaningless, and even a correct count would misreport progress because file sizes vary by orders of magnitude. The first-boot download already fixed its total up front but still counted files; it moves to the same size-based approach so both downloads behave identically.
