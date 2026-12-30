# eznest release notes

## 1.0.0-rc.12 testing preview

This is an open-source testing release for shops that want to try Ez Nest on a spare computer. It is not a production-certified print or cut release.

The latest published preview remains [rc.11](https://github.com/ezdesigns/eznest/releases/tag/v1.0.0-rc.11) until this draft is reviewed and published. Merging source changes does not update installed shops.

### What you get

- Windows: unsigned `eznest-setup.exe` for manual installation, plus `eznest-setup.exe.sha256`.
- Mac: Apple Silicon package `eznest-shop-arm64-1.0.0-rc.12.pkg`, signed, notarized and stapled, plus its SHA-256 file.
- Update notices stay off. This release does not turn on automatic updates.

### Windows warning

Windows will show **Windows protected your PC**: click **More info**, then **Run anyway**. Signed builds are coming.

Use a dedicated test PC and follow your shop's security policy. Do not skip the checksum check.

### Check the SHA-256

Download the installer and its matching `.sha256` file from the same release. If either file is missing, stop.

On Windows, from the folder that holds both files:

```powershell
$actual = (Get-FileHash -LiteralPath .\eznest-setup.exe -Algorithm SHA256).Hash
$expected = ((Get-Content -LiteralPath .\eznest-setup.exe.sha256 -Raw).Trim() -split '\s+')[0]
if ($expected -notmatch '^[0-9a-fA-F]{64}$' -or $actual -ne $expected) { throw 'Installer checksum mismatch' }
```

A matching checksum means the downloaded bytes match the published file. It is not a publisher signature.

On a Mac, compare `eznest-shop-arm64-1.0.0-rc.12.pkg` with `eznest-shop-arm64-1.0.0-rc.12.pkg.sha256` the same way.

### Try a first job

- Try the [two-panel sample](examples/eznest-first-nest.pdf?raw=1). Check for two through cuts and four kiss cuts before trying your own files.
- Fill spare space with sticker mixes. Check the added quantities before saving.
- Keep a shop-wide completed-nest total. On a new Windows installation, sharing the total and a random installation ID starts checked. Clear the setup checkbox or turn off **Settings → Public nest counter** to keep counting locally.
- Save feedback locally, then email it to eznestby@ezdesignstx.com. Leave out private details.
- Keep the existing host and data folder on upgrade. Check a copy of your work in your RIP before printing.

Physical printing, cutting, and signed Windows upgrades are not established by this testing preview.

[Current release checklist](docs/public-beta-launch.md) · [Change history](CHANGELOG.md)

## Archive · 0.12.0-beta.1 — Mixed-cut beta

- One piece now owns print artwork, its outer boundary and every interior cut.
- Separate thru-cut, kiss-cut and generic operations survive rotation, copies and sheets.
- Shareable exact/prefix input rules and per-operation output spot/layer names.
- Review per-piece cut counts; unresolved generic cuts require an explicit import choice.
- Reject conflicting names, duplicate cuts and paths without a unique piece owner.
- Remove recognized old registration paint so the RIP can create new sheet marks.
- Operation counts and output names in the export manifest, CSV and sorting guide.

Active PDF/AI jobs imported before 0.12 must be re-added and reviewed. Old frozen
packages and source files are untouched. Preserve app data and browser storage.

PDF-compatible AI only; SVG remains a separate workflow. No DeviceN cut colors,
EPS, color conversion, automatic bleed, inventory or direct printer/cutter control.
Supported ownership is geometric containment, not arbitrary Illustrator grouping.
Unknown marks embedded in print artwork cannot be removed automatically.
Actual shop ONYX/GoProduce validation and an equal-settings MX comparison remain open.

Extract the full unsigned Windows package and keep _internal beside eznest.exe.
See docs/PRODUCTION-FILES.md for supported structures and limits.
