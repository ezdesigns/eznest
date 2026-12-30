# eznest

**[Download the free preview](https://eznest.jeezlabs.io/#download)** · [Release notes and checksums](https://github.com/ezdesigns/eznest/releases) · [Support](mailto:eznestby@ezdesignstx.com) · [Report a bug](https://github.com/ezdesigns/eznest/issues/new/choose) · [Contribute](CONTRIBUTING.md)

Arrange designs on a roll, check the cut paths and save a print PDF. One Windows host holds the shop's material inventory. Designers open its address in a browser and have their own jobs. No OUTPUT account is required to nest.

- **Trying it alone?** Use a Windows 10 or 11 x64 test PC. Keep network sharing off and save to a regular folder for the [first job](#first-run).
- **Joining a shop?** Ask the host for the shop address and a one-use invite. Bookmark that address. [Designer guide](docs/employee-quick-start.md)
- **Trying the Mac preview?** Use a spare Apple Silicon Mac running macOS 26 with synthetic files only. Check the [published release notes](https://github.com/ezdesigns/eznest/releases) for restrictions before installation.

The website lists the available installers. This branch may include unreleased fixes. An update requires a published build and installation on the host. It does not run when a code change merges.

**Before production** check dimensions, bleed and both cut operations in your RIP using a copy of the job. Validate a small test cut on your equipment. Use only files from trusted sources.

**Shop data** lives on the host. Only that host opens the stock database. Keep it off shared drives and use the same data folder when updating. See [Shop invitations](docs/shop-invitations.md), [Security](SECURITY.md) and [Privacy and telemetry](#privacy-and-telemetry).

**Trademark.** Ez Nest is a project of EZ Designs. The software is [Apache-2.0](LICENSE). Third-party notices stay in [THIRD_PARTY.md](THIRD_PARTY.md) and `licenses/`.

The source version and channel are tracked in [version.json](version.json).

[Code signing policy](docs/code-signing-policy.md) · [SignPath release setup](docs/signpath-release.md)

Builds with the public nest counter default to sharing a cumulative count, a random installation ID and a report version. Clear **Share our completed-nest total** during Windows setup or turn it off under **Settings → Public nest counter**. The local counter keeps working. [Installer privacy notice](installer/privacy.txt)

[Shop setup walkthrough](docs/SHOP-SETUP-WALKTHROUGH.md) · [Designer quick start](docs/employee-quick-start.md) · [Host updates and rollout checks](docs/windows-updates.md) · [Security](SECURITY.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Contributing](CONTRIBUTING.md)

## Install

One Windows PC runs Ez Nest. The other computers only open a browser. The shop PC does not need Python or Git.

1. Get the Windows installer and its matching checksum from the same [published release](https://github.com/ezdesigns/eznest/releases).
2. Compare the SHA-256 before running it. If either file is missing or the checksum differs, stop. See [Windows verification](#windows-warning-screen).
   Windows will show **Windows protected your PC**: click **More info**, then **Run anyway**. Signed builds are coming.

3. Close any older Ez Nest, including a build still using port 8765. `Stop EZ Nest.cmd` in the old folder does that.
4. Run `eznest-setup.exe`. It installs to `C:\Program Files\eznest`. On the tasks page, **Desktop shortcut** starts checked. Clear it if you do not want the icon. The icon is created only when that task stays selected.
5. Leave **Start eznest when Windows starts** on if this PC should be ready after a reboot. That task is named `eznest`. It runs as the local user `eznest-svc`, which is not an administrator. The task uses limited rights. The password is random and is not written into the Ez Nest folder.
6. Leave **Shop network** off unless other PCs on this network will open the page. That choice is applied only on a fresh install. Background update checks default to off until you turn **Automatically check for updates** on in Settings (unless `EZ_NEST_UPDATES=0` forces them off). See [Update](#update).

The desktop shortcut, when you leave that task selected, opens the browser. The startup task named `eznest` does not. It runs as the local user `eznest-svc`. Closing the browser leaves Ez Nest running. `Stop EZ Nest.cmd` in the install folder stops it.

For a shared host, follow [Shops and invitations](docs/shop-invitations.md) before setup. A separate installation has its own inventory.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Program Files\eznest\install-shop.ps1" -DataDir "C:\ProgramData\eznest" -App "C:\Program Files\eznest\eznest.exe" -Lan 1 -StartAtBoot 1
```

Running the installer again over an existing copy does not change that task. Shop network in the installer is read only while the shop is being set up for the first time.

Settings and the hot-folder path for an installed copy live in `%ProgramData%\eznest`.

To build the installer on a Windows machine instead, install 64-bit Python 3.12 and [Inno Setup 6](https://jrsoftware.org/isinfo.php):

```powershell
py -3.12 -m pip install -r requirements.txt -r requirements-build.txt
py -3.12 build_windows.py --out ..\eznest-build
```

The result is `installer\Output\eznest-setup.exe`. The version number comes from `version.json`.

## Uninstall

Uninstall eznest from Windows Settings, or run the uninstaller in `C:\Program Files\eznest`.

That removes the program, the shortcuts the installer created, the `eznest` startup task, and the firewall rule named `eznest`. It removes the local user `eznest-svc` when Windows allows it. If that account is still signed in, uninstall disables the account instead. It also removes that account's permissions on `%ProgramData%\eznest` and on a local hot-folder path saved in `output-folder.json`.

`%ProgramData%\eznest\materials.sqlite3` stays on the host with the rest of that folder: shop settings, local activity, and a paired OUTPUT credential file if one was saved. `installer/uninstall-shop.ps1` leaves shop files in the data folder. `installer/eznest.iss` runs that script and has no step that deletes `{commonappdata}\eznest`. The RIP hot folder and the files already in it stay.

## First run

**[Download the sample PDF](examples/eznest-first-nest.pdf?raw=1)** to try a job without using customer artwork. In a demo shop, try one copy on a 14-inch roll with 12 printable inches. Set full and remaining length to 25 ft (300 in). Choose **In-house** and **Quick**. Look for two panels, two through cuts and four kiss cuts. Stop before confirming material use.

1. Open [eznest on this PC](http://127.0.0.1:8765/). For a solo test, choose **Use this PC for now** if offered. Start with an empty test job.
2. Upload a small design with known cut paths. Choose a test material. Set the printable width to the usable width of the roll.
3. Select **Quick**, then **Start nesting**. Confirm the expected piece count and preview.
4. Choose **Review and save** and save a local copy using **My computer** or **Browser download**. Keep this first export outside any watched print folder. Leave material unconfirmed for a dry run.

A shared shop uses one host. See [Shops and invitations](docs/shop-invitations.md) for setup and access recovery.

| File | What Ez Nest needs |
| --- | --- |
| PDF | Closed cut strokes it can map, and a closed outer boundary for each piece. |
| AI | The same, saved with Create PDF Compatible File. If it cannot be read, the page says Save as PDF. |
| SVG | A grouped piece with a clipping outline, a cut contour, or a path named `EZN_BOUNDARY`. |

PDF and SVG do not share a batch. Check [current import limits](import_limits.py) for this build. Width is the material. Length comes from the layout.

If the save cannot see the hot folder or the share, the page says so and does not pretend the job was sent. Check the path, and that this PC can open the share. A hot folder on another PC is a share. This installer cannot change that share's permissions. On the RIP PC, the account that runs Ez Nest needs write access to the folder.

Leave colors as they are in the file. Set the printer ICC and registration marks in the RIP.

## Windows warning screen

Read the release-specific publisher information and [code signing policy](docs/code-signing-policy.md). An unsigned testing preview can show an unknown-publisher warning. Use a dedicated test PC and follow your shop's security policy.

From the folder holding both files, use PowerShell to compare the installer with its published checksum.

~~~powershell
$actual = (Get-FileHash -LiteralPath .\eznest-setup.exe -Algorithm SHA256).Hash
$expected = ((Get-Content -LiteralPath .\eznest-setup.exe.sha256 -Raw).Trim() -split '\s+')[0]
if ($expected -notmatch '^[0-9a-fA-F]{64}$' -or $actual -ne $expected) { throw 'Installer checksum mismatch' }
~~~

A matching checksum verifies the downloaded bytes. Publisher trust and the signed update manifest are separate checks.

## Update

**Update** is in Settings, with **What's new** and **Report a problem**.

Background update checks are **off** by default (`"updates": false` in `shop.json`). Ez Nest does not call GitHub, and does not read an update token, until you enable Settings → App updates → **Automatically check for updates** (which stores `"updates": true` in `shop.json`) and `EZ_NEST_UPDATES` is not `0`.

Setting `EZ_NEST_UPDATES=0` (or running `--shop-test`) forces update checks off even when Settings is saved on. Leaving `EZ_NEST_UPDATES` unset obeys the saved `shop.json` preference; setting `EZ_NEST_UPDATES=1` alone does not turn checks on.

When enabled, Ez Nest looks for a newer release at startup and every six hours. It downloads an installer only when the signed update manifest checks out and the file matches that manifest. For signed Program Files installations, **Install when finished** opens a separate helper and asks for Windows administrator approval. It waits for the current job to be sent or explicitly discarded, then installs and restarts the existing limited `eznest-svc` task. A failed startup restores the previous files. Settings, local activity and hot-folder contents stay in their existing locations.

Unsigned builds still require a manual installer upgrade. The managed helper requires a signed app and installer from the same certificate, the default data directory/port, and an existing limited startup task. See [update testing and recovery](docs/windows-updates.md).

Pre-releases show up only when Settings → App updates → Testing newer versions → **Include preview releases** is on.

A public repository needs no token. For a private-repo mirror, set `EZ_NEST_GITHUB_TOKEN` on the process that runs Ez Nest, or on Windows store a generic credential named `eznest/github-token`. A token in `shop.json` or a `github-token` file is ignored. Delete an old `github-token` file if one is still in the data folder. The token is sent only to GitHub, and only while update checks are on. The release URL and the problem-report link can be changed without rebuilding. See [Contributing](CONTRIBUTING.md).

## Report a problem

Choose **Feedback** in the app, then **Review & save a copy**. **Save report** works locally without an account. **Email feedback** opens a message to [eznestby@ezdesignstx.com](mailto:eznestby@ezdesignstx.com) without attaching the report. Copy only the details you want to share, such as version, platform, expected result and steps using synthetic data. Leave out private artwork, names, paths, codes, logs and credentials. **Open GitHub** still opens the [issue chooser](https://github.com/ezdesigns/eznest/issues/new/choose) for a public report. GitHub requires sign-in and issues are public. Follow [SECURITY.md](SECURITY.md) for private security reports.

## Privacy and telemetry

The host processes the artwork locally. The optional community counter described above works independently of OUTPUT accounts and shop activity sharing. Turning it off stops future reports. Previously shared totals remain counted. [See what is sent](installer/privacy.txt).

[Join the OUTPUT waitlist](https://output.jeezlabs.io/waitlist) to find partners or offer spare capacity. Shops offering production can choose up to three materials and an optional team size range. Review each printable width and approximate free length, then tick **Include this with my signup** only if you want to share the selection. A preview opened from eznest can leave those details in browser history. The waitlist does not reserve stock or send jobs.

Nesting works offline. Activity sharing stays off until the host opts in. See [OUTPUT pairing](docs/output-pairing.md) for connection availability.

A paired host, or `EZ_NEST_OUTPUT_UPLOADS=1` with `EZ_NEST_OUTPUT_TOKEN`, can turn on activity sharing with **Enable sharing** after a current OUTPUT check-in. `EZ_NEST_OUTPUT_UPLOADS=0`, including `--shop-test`, turns delivery off and does not by itself satisfy the connection. **Stop sharing** stops later activity sends. **Disconnect** removes the paired credential. Pair again from Settings or the status dot. Neither deletes records the service already accepted.

The consented payload is the `eznest-observation/1` projection described in [OUTPUT sharing](docs/output-telemetry.md). The local proposal, which is not itself uploaded, is in [the telemetry contract](docs/telemetry-contract.md). A consented event can include:

- a stable installation id, opaque layout and request ids, event time, app version, and event type
- a standard material category: `moto_regular`, `moto_holographic`, `moto_chrome`, `custom`, `unknown`, or null
- measurement bands for length, width, area, unused printable percent, piece count, sheet count, search time, and stock ranges

The host IP address and the shop credential go with those HTTPS requests. Exact quantities stay on the host.

Never sent: artwork, files, filenames, customer names or contacts, job codes, roll ids, custom material names, or exact dimensions, quantities, stock, and search time.

The default OUTPUT service is `https://output.jeezlabs.io` (`/api/shop/agent/pair` for pairing, `/api/shop/agent/check-in` for the app-version check-in, and `/api/shop/telemetry` for events after consent). Change the saved address only on the shop computer. It must be `https://output.jeezlabs.io`, or the exact https origin in `EZ_NEST_OUTPUT_URL` set before Ez Nest starts. The environment variable wins. The value must be an `https` origin with no path, query, username, or password. Redirects are not followed. Changing the address does not turn activity sharing on.

### What OUTPUT sees

| When | Fields |
| --- | --- |
| Pairing, once | Computer name (`hostLabel`), installation id (`hostRef`, when it is 32 lowercase hex) |
| Check-in | App version (`appVersion`) only |
| After **Enable sharing** | The `eznest-observation/1` fields listed above, for new activity |

The shop credential is the HTTPS bearer token on check-in and on consented events. OUTPUT also sees the host IP address on those requests.

Never sent: artwork, files, filenames, customer names or contacts, job codes, roll ids, custom material names, exact dimensions, quantities, stock contents, or search time.

Sharing capacity and availability with the OUTPUT network is a separate opt-in. It stays off and does not send that information. OUTPUT is pre-revenue. Money elsewhere in OUTPUT, when enabled, is Solana devnet test tokens. Ez Nest does not send a price.

After pairing, the browser workspace stays open if OUTPUT is unreachable, for 14 days from the last successful check-in (`CHECK_IN_MAX_AGE_DAYS`). A banner shows after 3 days. A revoked credential is reconnected from the status dot or Settings → OUTPUT connection. The home screen does not show an OUTPUT prompt. `EZ_NEST_DEV_NO_OUTPUT=1` works only with `--dev` on a source checkout and shows `DEV MODE: not connected to OUTPUT`. Installed builds ignore it. These connection states do not block API access; host, session, PIN, and host-only checks still apply.

## Shop network

By default, the host is local to this computer. For shared stock use [one Windows host and invitations](docs/shop-invitations.md). An existing PIN-based shop can continue to use its PIN. Keep the service on a trusted private network. Plain HTTP exposes sessions to anyone who can monitor that network. Use [local HTTPS](SECURITY.md) when possible and never forward the port to the internet.

## OUTPUT

[Join the OUTPUT waitlist](https://output.jeezlabs.io/waitlist) if you want to send work to a partner or take on work from other shops. Local nesting and inventory are independent of that waitlist. See [OUTPUT pairing](docs/output-pairing.md) for connected installations.

## Limits

One material and up to 800 pieces. PDF/AI uploads stream to disk without a fixed file-size cap; available disk, processing memory, and the 25-page limit still apply. The page has Material and stock for the roll on this host. There is no separate order or parts inventory. No EPS, no DeviceN cut colors, and no direct printer or cutter control. Nesting is heuristic. Read [supported files](docs/PRODUCTION-FILES.md).

Not in v1: job history, order intake, and cost tracking as a product.

## Nesting benchmark

`tools/nest_bench.py` runs a fixed set of jobs through the shop nesting entry
point and records roll length, utilization, wasted area, wall time, seed, and
an exact all-pairs gap check. The outlines live in
`tools/fixtures/nest_outlines.json`. Results and the iteration log are in
[the nesting benchmark notes](docs/nesting-benchmark.md).

```bash
python tools/nest_bench.py --out tools/fixtures/nest_bench_baseline.json
python tools/nest_bench.py --compare tools/fixtures/nest_bench_baseline.json new.json
```

Compare exits with an error when any case uses more than 0.3% extra length,
loses more than 0.3% utilization, or fails validation. It does not call the
network.

## Develop

Contributing, tests, and the version source are in [CONTRIBUTING.md](CONTRIBUTING.md).

From source, with 64-bit Python 3.12:

```powershell
py -3.12 -m venv .local/venv
.local/venv/Scripts/python.exe -m pip install -r requirements.txt
.local/venv/Scripts/python.exe launcher.py --web
```

On Linux or macOS, use `python3` and `.local/venv/bin/python`. Then open `http://127.0.0.1:8765/`.

```bash
docker build -t eznest .
docker run --rm -p 8765:8765 eznest
```

### Illustrator pilot

The [Illustrator pilot](illustrator/START%20HERE.txt) runs on the same PC as Ez Nest. Run `illustrator/Nest in eznest.jsx` through Illustrator's
File > Scripts > Other Script. It exports a separate
production copy using your chosen Adobe PDF preset and opens a local handoff.
The first run remembers the PDF preset, material, width and existing bleed;
later runs load an empty workspace automatically. Choose sets, review and send.
Run `EZ Nest Settings.jsx` to change saved choices. An existing job requires
explicit replacement. See the pilot guide to add the script to Illustrator's menu.
The pilot uses `print`, `thru-cut`, and `kiss cut` layers and Regular material.
Use a test hot folder first. Live Illustrator host and ONYX validation are still
required; automated bridge tests do not establish physical production readiness.

## License

Ez Nest is Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Ez Nest is a project of EZ Designs. Dependencies keep their own licenses. See [THIRD_PARTY.md](THIRD_PARTY.md) and `licenses/`.


## Setup preview

![First-run setup](docs/screenshots/first-run.png)

![Settings](docs/screenshots/settings.png)

### Saved materials in the simple browser page

Use the material buttons below the preview. **Custom** creates a named preset;
**Edit** in the Material row changes the selected roll. Save the roll width, printable width,
spacing and edge clearance together. Enter the length left on a roll if known;
update it after actual printing. Preparing a file never deducts stock. Presets
stay in this browser. Chrome and Holographic are names for already prepared art,
not automatic specialty color preparation. App settings remain in the top-right
Settings corner.

### Separate local trial

`launcher.py --shop-test` starts a separate local trial with TEST output, update checks off, and OUTPUT delivery off. It refuses an occupied port and does not adopt an existing unmarked data folder. `Prepare and Nest.jsx` is the short-flow entry point for the Illustrator production-copy export. It does not add recoloring or bleed generation. Physical print and cut acceptance remains an operator test.
