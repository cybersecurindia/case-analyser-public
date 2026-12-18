# Release and Versioning Policy

Procedure details: `docs/RELEASE.md`.

## Version numbers
* Semantic versioning `MAJOR.MINOR.PATCH` (e.g. 1.0.0), single source `__version__` in `analyser/core/version.py`.
  * MAJOR: changes to the case format that older versions cannot read, or changed meaning of results.
  * MINOR: new features / formats, backwards-compatible case upgrades.
  * PATCH: fixes that do not add features.
* Pre-releases carry a suffix (`1.1.0-rc.1`) and are never offered on the stable channel.
* Every build also identifies its git commit: the displayed version is `<semver>+<commit>` (`.dirty` when built
  from uncommitted changes — such builds must not be used for casework).
* The version is shown in Help › About and recorded in every report, export manifest, `manifest.json`, the case
  (`tool_version` at creation) and in every sealed audit row (`audit_chain.tool_version`).

## Releases
* A release is an annotated (preferably GPG-signed) git tag `v<__version__>` on a commit whose automated tests pass and for which a validation
  report has been produced and signed off.
* The release installers are built reproducibly from the tag (`RELEASE=1 installer/build.sh`), code-signed with the
  customer's certificate, and their SHA-256 values are published with the release (`SHA256SUMS.txt`).
* Release notes list changes, fixed issues, known limitations and whether re-validation of specific functions is
  required.

## Update channels
* `stable` (recommended for casework): the auto-updater installs only tagged releases `vX.Y.Z`.
* Branch (default `main`): development builds; not for casework.
* `pinned.txt`: no updates at all (e.g. during a trial).

## Re-validation
Each new release is validated (docs/validation/validation-plan.md §8) before it is installed on casework machines.
