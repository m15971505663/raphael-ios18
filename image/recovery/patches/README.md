# Recovery Dropbear local patches (T-M2-02)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`pins/tooling.toml [dropbear]` pins upstream Dropbear 2024.86 (source archive
never committed; fetched into gitignored `research/inputs/`).  Local patches
live here with `Origin:`/license/hash metadata in `ORIGIN.toml` and are applied
in sorted order to a fresh extraction of the pinned archive by
`image/recovery/build.py`:

| patch | purpose |
| --- | --- |
| `0001-accept-noop-recovery-flags.patch` | Accept `-E`/`-s`/`-j`/`-k` as no-ops when syslog/password-auth/port-forwarding are compiled out, so the contract-fixed `init` argv stays uniform while the binary still omits those code paths. |

Rules:

- `build.py` verifies each patch SHA-256 against `ORIGIN.toml`, applies with
  `patch -p1 --forward --batch --no-backup-if-mismatch` (no fuzz/skip), and
  records every patch path/hash/origin/license and the `patched` flag in the
  payload `ORIGIN.toml` and `manifest.json` (`sshd.build`).
- A missing/mismatched hash or failed apply aborts the build with no partial
  output.  If the patch list is empty the metadata explicitly records
  `patch_state = "unpatched"`.
- Patches modify only the pinned upstream source tree; the upstream archive
  itself is never stored in the repository.
