# Launch readiness

Reviewed 15 December 2026 against version `1.0.0-rc.12` in `version.json`. The channel string there is still `Free public testing preview`. This note is for a public launch in early January 2027. It does not publish a release.

## What changed in this branch

- A new Windows install checks for updates. A notice is shown only when the pinned key accepts `update-manifest.json`. Choosing Update still waits until the current job is finished or discarded, then asks before installing. `EZ_NEST_UPDATES=0` and a saved `updates: false` stay off. Signature and publisher checks are unchanged.
- The first screen says what leaves the PC. **Send the public nest count** can be turned off there or in Settings. That is the only send that happens without a separate choice.
- Feedback still opens GitHub. It also has **Email feedback**. The address is `REPLACE_BEFORE_LAUNCH@example.com` in `shop_deploy.SUPPORT_EMAIL`. It is not a monitored inbox.
- **Report a problem** opens the existing bug-report form. The old `tester-problem.yml` template is not in this repo.

Copies installed before this change that already have `updates: false` in `shop.json` stay off. That file does not record whether false was a choice or the old default, so this branch does not flip it.

## Launch blockers

1. **The update signing key is still the placeholder.** `update_manifest.PUBLIC_KEY` is `PLACEHOLDER`. With that value every manifest fails and no shop sees an update notice, even with checks on. The owner has to put in the real public key and publish signed manifests. Do not weaken the signature check to get notices out sooner. See `docs/update-signing.md`.
2. **The Windows installer is still unsigned.** SmartScreen will warn. Managed upgrades also expect a signed installer and a matching publisher. README still tells people how to get past SmartScreen because that is still true. Remove that warning only after a signed installer ships.
3. **The support address is a placeholder.** Replace `SUPPORT_EMAIL` (or set `EZ_NEST_SUPPORT_EMAIL` on the shop PC) before the launch video, or the Email feedback link goes nowhere useful.
4. **OUTPUT's public waitlist is not confirmed from this repo.** `docs/public-beta-launch.md` still says the waitlist can answer 503. The in-app OUTPUT link points at `https://output.jeezlabs.io/`. Confirm that page before the video.
5. **The download page may still point at an old build.** `docs/automatic-release.md` says the landing page was pinned to `rc.5`. This repo does not contain that page. Point it at the release you actually ship.
6. **`version.json` still says this is a free public testing preview, and the version is still a release candidate.** Ship the version and channel string you want people to see. A pre-release install follows the test channel, so it will keep offering pre-releases until the channel is stable.

## Nice to have

- Soften the first-screen OUTPUT pitch ("Want to earn more?") if the launch video should not lead with that.
- The installer still opens `http://127.0.0.1:8765/web` at the end. It works. It is a clumsy address to show on camera.
- `docs/public-beta-launch.md` is still titled as an rc.11 candidate. `docs/GITHUB-WALKTHROUGH.md` and `docs/RELEASE-NOTES.md` describe much older betas.
- Join-a-shop still suggests `http://SHOP-PC:8765`.
- Already-installed preview copies stay on the old "updates off" setting until someone opens Settings. Say that in the launch video if those shops should update.

## Owner-only

Do not do these in a pull request or on the shop PC from here:

- Generate or commit the update-signing private key, or replace `PUBLIC_KEY` except as a reviewed owner change.
- Sign the installer, set `WINDOWS_CERT_*` or `EZNEST_SIGNING_PUBLISHER`, or publish a release. Pull requests 132 and 133 are the signing work and were left alone.
- Attach a signed `update-manifest.json` to a release, or mark a draft release as the public download.
- Change the running shop PC, its data folder, or any secret, token, or certificate.
- Edit the landing site's download pin if that site is a different repo.
- Invent a real support inbox. Only the security contact in `.github/ISSUE_TEMPLATE/config.yml` is a real address, and it is not the product feedback address.

## Updates

rc.11's changelog said new Windows installs check for updates. The code after that, and the unreleased note before this branch, left notices off until Settings was saved on. This branch makes a new install check. The check does not install by itself.

What still has to be true before a shop sees a notice:

- `updates` is true (the new default, or Settings turned it on).
- `EZ_NEST_UPDATES` is not `0`.
- The release is newer, matches the stable or test channel, and includes a manifest the pinned key accepts.
- The downloaded file matches the hash in that manifest.

Active work is already guarded. A download is refused while a search is running, and the install queue waits while a layout is running or ready but not yet sent. That behavior was left as it is.

## Feedback

The app already had a Feedback button. It opens GitHub and can save `EZ-Nest-feedback.txt` locally. People without a GitHub account had no simple path. **Email feedback** is that path. The address is a config placeholder.

## Privacy

What leaves the PC:

| When | What | Choice |
| --- | --- | --- |
| Update checks are on | A request to GitHub for the release list. No artwork. | On for a new Windows install. Off in Settings, or `EZ_NEST_UPDATES=0`. |
| A layout is finished | Completed-nest count and a random installation ID to `https://output.jeezlabs.io/api/community/eznest`. | On unless **Send the public nest count** is off, or `EZ_NEST_COUNTER_UPLOADS=0`. |
| The host connects to OUTPUT | Computer name and installation id once, then the app version on check-in. | Off until the host connects. |
| Activity sharing | The consented `eznest-observation/1` fields. No artwork or customer names. | Off until **Enable sharing**. |
| Stock summary | Not sent. `output_remote.READY` is false. | Off. |

The installer finish page and the first screen both say this in short form. There is no separate crash report.

## First run

A new shop sees a short tour, then a choice to create a shop, join one, or use this PC for now. Nesting does not require OUTPUT. The tour's OUTPUT pitch is the main thing that may feel early for a launch video. Developer-facing leftovers are listed under nice-to-have. The missing issue template and the update-check instructions that described a checkbox the installer does not have are fixed in this branch.

## Docs that were wrong for launch

Fixed here: the README told people to leave a **Check for app updates** installer task unchecked and to set `EZ_NEST_UPDATES=1`. That task is not in the installer, and the variable only forces checks off when it is `0`. The same correction is in `SECURITY.md`, `CONTRIBUTING.md`, `docs/windows-updates.md`, `docs/public-beta-launch.md`, and the shop setup walkthrough. The README "Download ZIP" line had a broken arrow character. That is fixed.

Left for the owner: SmartScreen / unsigned wording, the testing-preview channel string, the landing download link, and the support address.
