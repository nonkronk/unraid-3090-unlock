# Technical reference

## Verified target and provenance

| Component | Version |
| --- | --- |
| Unraid | 7.3.4 |
| Kernel | `6.18.58-Unraid` |
| NVIDIA driver used for successful test | `615.78.08` |
| GPU | RTX 3090 GA102, PCI ID `10de:2204` |
| GPU Unlock source | `Zagitta/gpu-unlock@649b36c27178fdf9fcaafd767d60dfbb78b6caa2` |
| NVIDIA firmware source version | 610.43.03 |

The plugin downloads a prebuilt **GPL** module for this exact kernel.
To avoid distributing NVIDIA blobs, it extracts the pinned firmware
**on the user's host**, from NVIDIA's own files, never from a copy this
repository hosts. `vendor/zagitta-firmware/` carries unmodified copies of
upstream's firmware-generation scripts (`generate_v67.py`,
`artifacts-610.43.03.json`, `extract_boot_assets.py`) plus `fetch_artifacts.py`,
each covered by Unraid's own `<FILE>` SHA-256 pinning so install-time
integrity does not depend on fetching them live from another repository
(see `vendor/zagitta-firmware/PROVENANCE.md`). `runtime/fetch-firmware.py`
tries, in order, a file staged by the user, NVIDIA's own `.run` installer
(two mirrors), CachyOS's package, then Arch Linux's package archive --
every source verified by the SHA-256 of the *extracted* bytes, never by
HTTP status or a whole-file hash that only one specific build would match
(one upstream mirror now serves an HTML page with a 200 status for the
file it removed, which is exactly the failure mode that hash-only trust
catches and an HTTP-status check would not). That installation uses
Python 3, zstd, curl and tar; `runtime/prepare-firmware.sh` preflights all
of them, plus free space and DNS, before attempting anything. Scripts
refuse to configure boot until the module and firmware have been
prepared.

Unraid plugin source: `RTX-3090-Unlock.plg`.
Early loader: `runtime/early-load.sh`.
Offline-tested boot preparation: `runtime/configure-boot.py`.

## Build the module/payload yourself

On Ubuntu 24.04 x86-64 or equivalent:

```bash
sudo apt-get update
sudo apt-get install -y build-essential bc bison flex libelf-dev libssl-dev \
  kmod curl jq unzip squashfs-tools xz-utils zstd ca-certificates \
  git python3 binutils
bash tests/test-static.sh
bash scripts/build-local.sh /tmp/unraid-gpu-unlock-build
```

Use a fresh absolute work directory. Output:
`/tmp/unraid-gpu-unlock-build/artifact/flash`.
The script downloads official Unraid 7.3.4 configuration and Linux 6.18.58
sources, prepares the kernel build tree, builds the upstream module, generates
firmware, and validates the offline payload. It **does not install anything
on the Unraid host**. Bitwise reproducibility is not claimed.

To benchmark, install the CUDA build of PyTorch with
`python -m pip install -r bench/requirements.txt` (CUDA 13.0 wheels; needs a
driver reporting CUDA 13.0 or newer), then run `python bench/gemm.py`. It uses
8192x8192 GEMM, 15 matmul operations per round, 3 rounds, and explicit FP32
accumulation. The script refuses a CPU-only PyTorch build with instructions.

## Published modules

After an Unraid kernel upgrade, if no module is staged for the new
`uname -r`, the install script and `runtime/early-load.sh` try
`runtime/module-manager.py ensure --kernel <release>` before giving up.
It downloads `modules.json` from this repository's `modules` GitHub
Release (`DEFAULT_MANIFEST` in `module-manager.py`), looks up the running
kernel, and only accepts a module whose SHA-256 matches the manifest entry
*and* whose own `modinfo -F vermagic` reports that exact kernel. Exit codes:
`0` ready, `3` kernel not in the manifest, `4` network/verification
failure, `5` quarantined (see below), `1` other error -- all of which fall
through to the existing "never fail at boot" path and a normal NVIDIA load.

`modules.json` is rebuilt by `.github/workflows/build-modules.yml` from
`modules-matrix.json`, which lists every `(unraid_version, kernel_release)`
pair to build and whether it has been confirmed on real hardware
(`"supported"`) or is CI-built and metadata-checked only
(`"build-only"` -- see `tests/test-payload.sh`). Add a kernel there and
open a PR to get a module published for it; the workflow runs on
`workflow_dispatch` or when that file changes on `main`, using the same
`scripts/build-local.sh` pipeline described above, so it never touches a
GPU or needs Unraid hardware.

If a boot attempt to load a module never returns control (a hang or crash
rather than a clean failure), `runtime/early-load.sh` detects the stale
marker it wrote before the `modprobe` call on the *next* boot, writes that
module's SHA-256 to `<plugin>/quarantine/<kernel>`, and falls back to
normal NVIDIA instead of retrying the same module forever. `ensure`
refuses a quarantined digest (exit `5`) until the marker file is removed
or a different module (a different SHA-256) is staged or published.

## Build for another Unraid kernel

Building and staging a module yourself is still useful for a kernel that
is not in `modules-matrix.json` yet, or to validate one locally before
proposing it there. Use the same Linux x86-64 build dependencies listed
above. Determine the
target server's Unraid version and its exact `uname -r`, then run:

```bash
bash scripts/build-local.sh /tmp/gpu-unlock-build UNRAID_VERSION KERNEL_RELEASE
```

For example, use `7.3.4` and `6.18.58-Unraid` for the included build.
The script downloads the matching official Unraid kernel configuration,
prepares the Linux source, builds upstream's module, and validates module
metadata. The kernel sources or build can fail on some Unraid releases;
a successful build does not constitute hardware validation.

Copy only the built `gpu_unlock.ko` from
`/tmp/gpu-unlock-build/artifact/flash/config/plugins/RTX-3090-Unlock/payload/KERNEL_RELEASE/`
into the same `/boot/config/plugins/RTX-3090-Unlock/payload/KERNEL_RELEASE/`
directory on the Unraid flash before installing the plugin. The installer
then generates the required firmware locally and checks the module's
`vermagic`. No kernel build is attempted on the Unraid host.

GPU selection uses `gpu_unlock.targets=all` for fresh installations.
The upstream kernel module checks its own supported device IDs and skips
already bound cards. Existing single-device boot entries remain valid.
Passthrough-bound devices are not reassigned.

## Boot ordering

Unraid installs plugins in ASCII filename order. `RTX-3090-Unlock.plg` sorts before `nvidia-driver.plg`, so a numeric `00-` prefix is unnecessary. This ordering is part of the current compatibility contract.

On Unraid, udev can load NVIDIA before plugins run. For a fresh supported
Syslinux setup, the installer preserves the default `Unraid OS` entry and
other kernel options while adding `gpu_unlock.targets=all` and four NVIDIA aliases
to `modprobe.blacklist=`. It backs up the boot configuration and adds a
non-default `Unraid OS (No GPU Unlock)` entry with the original arguments.
Previously modified boot configurations are not blindly rewritten. A legacy
manual `00-gpu-unlock` setup can be adopted unchanged, but **no recovery entry
or new boot-configuration backup is created** in that case. The loader attempts
GPU Unlock **before** explicitly loading the normal NVIDIA driver.

The loader validates the target syntax, activation marker, staged firmware,
kernel-module vermagic and NVIDIA autoload blacklist. It refuses late execution
if the NVIDIA driver is already loaded. The upstream module selects its supported
PCI IDs and skips cards bound to other drivers. A successful module load alone is
not proof of an unlock: check `gpu_unlock: unlocked` in dmesg.

Other Unraid kernels require a matching module build and separate validation.
There is no guarantee of benefit for quantized LLM inference, VFIO passthrough,
or any particular GPU.

## Failure handling

Unraid moves a plugin whose install script fails at boot to
`/boot/config/plugins-error`. On a boot entry this plugin configured, NVIDIA
autoload is blacklisted, so losing the plugin would leave the GPU without a
driver on later boots and make the uninstaller unreachable. The install script
therefore preserves registration when `gpu_unlock.targets=` is on the running
command line or a managed installation has both its ownership marker and rollback
record. On a configured boot it attempts normal NVIDIA initialization when
necessary. It still refuses (exit 1) on a fresh installation that cannot be
completed. A successful configuration without the running boot target reports
**GPU Unlock pending restart** at normal severity and skips the early loader.
On a configured boot, a positive upstream kernel log message is required to
report **GPU Unlock confirmed at boot**; otherwise activation is unconfirmed.
Boot-time confirmation is not a live status check after suspend.
`tests/test-install.sh` exercises these paths in a sandbox.

## Releasing

Every `<FILE>` in `RTX-3090-Unlock.plg` carries a `SHA256`. Unraid only
replaces a file that already exists on the flash when its hash no longer
matches, so without hashes an update would keep running old scripts.

After a change to `runtime/` is merged to `main`:

```bash
python3 scripts/pin-runtime.py <merged-commit-on-main> [--module path/to/released.ko]
```

then bump the plugin `version` (`YYYY.MM.DD` plus an optional letter; Unraid
compares with `strcmp`) and commit. `tests/test-pins.py` fails CI if a pinned
commit is not reachable from `HEAD` or a hash does not match.

`.github/workflows/check-pinned-urls.yml` runs weekly (and on
`workflow_dispatch`) and calls `runtime/fetch-firmware.py` against the real
network -- the exact code path a fresh install uses, not a separate probe
that could drift from it -- opening a GitHub issue if every source fails
and closing it automatically once one works again. This is how the next
removed/moved mirror gets caught before a user's install does.

## Licensing

The module and Unraid adaptation are GPL-2.0-only.
NVIDIA firmware is generated locally from pinned NVIDIA input archives,
with the full NVIDIA license copied alongside it. The repository and
GitHub releases do not host NVIDIA firmware.
