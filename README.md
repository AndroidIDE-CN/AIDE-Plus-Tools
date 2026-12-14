# AIDE-Plus-Tools

[中文](README.zh-CN.md)

Repackages official **aarch64 Linux** builds of developer tools so that they run on **arm64 Android**, publishes them as
GitHub Releases and lists them in [`index.json`](index.json). The AIDE+ app reads that file to install and upgrade tools;
nothing in this repository is compiled, and no tool is bundled in the app.
kotlinc is the exception: there is no official build that runs on Android, so its package holds files built in the AIDE+
repository.

| Tool | Upstream | What is changed |
|---|---|---|
| clice (C/C++ language server) | [clice-io/clice](https://github.com/clice-io/clice) | ELF interpreter and RUNPATH of `bin/clice`; see [tools/clice](tools/clice/README.md) |
| CodeGraph (code graph for AI agents, bundles Node.js) | [colbymchenry/codegraph](https://github.com/colbymchenry/codegraph) | nothing; see [tools/codegraph](tools/codegraph/README.md) |
| kotlinc (Kotlin compiler with KSP and the usual compiler plugins) | [JetBrains/kotlin](https://github.com/JetBrains/kotlin) | converted to DEX in the AIDE+ repository and released by hand; see [tools/kotlinc](tools/kotlinc/README.md) |

These are unofficial packages. Please report problems with the tools themselves upstream only after checking that they also
happen with the official build.

## What is in a package

`<tool>-<upstream-official-version>-android-arm64.zip`, with a single root directory `<tool>/`:

- every file of the official release, byte for byte, except the ELF files listed in `patches` of `tool.json`;
- the GNU/Linux runtime libraries the program needs (glibc, and for some tools libstdc++/libgcc), taken from the
  [Termux glibc packages](https://github.com/termux-pacman/glibc-packages) at a fixed version and SHA-256;
- licenses, `NOTICE-ANDROID.txt` (origin of every part, where to get the sources) and `aide-component.json`
  (machine-readable description).

New release tags, asset names and app display use the upstream official version. The positive `revision` field in the descriptor stays for compatibility with released AIDE+ clients: old `-N` releases remain in the index, and the official release has a larger compatibility value. Rebuilding an official tag reuses that value and replaces assets with the same names; it does not create another revision tag.

Requirements on the device: arm64, Android 8.0 or later, and a way to execute a glibc loader (AIDE+ uses PRoot; a plain
Android app may not execute files from its data directory).

## How it stays trustworthy

- Inputs are pinned: the upstream archive must match the SHA-256 in `tool.json` (if listed), GitHub's asset digest and the
  project's own checksum file (if it has one); the Termux packages and every library inside must match `runtime/manifest.json`.
- After patching, the packager compares the ELF file with the official one: only the interpreter, RUNPATH and the sections
  patchelf has to move may differ. All other sections, symbols, dynamic entries and every byte that is loaded into memory
  must be identical, otherwise the build fails (`packager/elf.py`).
- Every package is built twice and must come out identical; a separate job checks it again against the official release and
  runs it on a real arm64 machine (for clice: `--version` and an LSP session with diagnostics and completion).
- A new tag uses a draft until all files are uploaded. Rebuilding an existing official tag keeps the Release and download URLs and replaces only the same-name assets. Historical `-N` releases are not deleted.
- Third-party actions are pinned to commits; only the two jobs that publish have write access; no secrets are needed.

## index.json

`https://raw.githubusercontent.com/AndroidIDE-CN/AIDE-Plus-Tools/main/index.json`

It lives in the main branch rather than as a release asset: the address never changes, it works through GitHub mirrors, it
has a history, and replacing a release asset would mean a moment without any file. It is always regenerated from **all**
published releases, so reruns, parallel runs and deleted releases cannot leave stale entries, and a concurrent update simply
makes the push non-fast-forward and is retried.

## Building locally

Linux with Python 3.10+ and patchelf 0.18.0 (Ubuntu 24.04 has both):

```sh
python3 -m unittest                                   # tests, no network
python3 -m packager build --tool clice                # newest stable release; --version / --revision to choose
python3 -m packager verify out/clice-1.0.0-android-arm64.zip
python3 -m packager smoke  out/clice-1.0.0-android-arm64.zip   # on arm64, or with qemu-user binfmt
```

Under `qemu-user` the clice LSP smoke test cannot open its database (large sparse mappings are refused); use an arm64 machine.

## Releasing

`release.yml` looks for new stable upstream releases every day. Run it by hand (*Actions → release → Run workflow*) to
choose a version, publish a preview, or rebuild an existing version (`force`, reuses its official tag and asset names).
Selecting `kotlinc` or manual `all` also repackages kotlinc from its existing legacy package. Previews are never
published automatically.

Repository settings: *Actions → General → Workflow permissions* can stay read-only, the workflows request what they need.
GitHub disables schedules in repositories without activity for 60 days; re-enable the workflow if that happens.

## Upgrading the runtime libraries

```sh
python3 -m packager runtime check          # manifest vs. Termux
python3 -m packager runtime update glibc   # rewrites runtime/manifest.json
```

The loader and `libc.so.6` must come from the same build, so the whole package is upgraded at once. Check the `sources` links
by hand, open a pull request (CI builds and smoke-tests all tools) and then run `release` with `force`. Termux keeps only its
newest packages; the ones in use are archived as `runtime-<package>-<version>` releases here.

## Adding a tool

Create `tools/<id>/tool.json` (see the existing ones): upstream repository, tag and asset pattern, entry, files to patch,
runtime libraries, licenses, smoke steps. Add the id to the choices in `release.yml`. The app has to know the id before it
offers the tool.

## Licenses

The scripts are under the [MIT license](LICENSE). Each package contains software under its own licenses, listed in its
`NOTICE-ANDROID.txt` and `licenses/`: clice is Apache-2.0, CodeGraph and Node.js are MIT (Node.js bundles further components,
see its license file), glibc is LGPL-2.1-or-later, libstdc++ and libgcc are GPL-3.0-or-later with the GCC Runtime Library
Exception.
