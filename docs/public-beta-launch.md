# Free public testing launch

Use the [published releases](https://github.com/ezdesigns/eznest/releases) to confirm the current version. The [rc.12 preview](https://github.com/ezdesigns/eznest/releases/tag/v1.0.0-rc.12) is available for manual testing. Check platform limits before installing. Use a spare computer and synthetic files, including for the Apple Silicon Mac preview.

## What shops receive

Ez Nest runs locally on Windows. Install it on one shop host; designers join that
host in their browsers and share its materials. Each designer keeps their own
job. A separate installation creates a separate local shop. No OUTPUT account
is required to nest. OUTPUT connection and activity/capacity sharing remain
separate opt-ins. Do not change an existing shop's data directory during an update.

## Updates

Code changes do not immediately change installed shops. A versioned release must
pass tests and installer acceptance, then be published. In the candidate, new Windows installs do
not check for updates until the host opts in. The rc.11 preview has different defaults. Preview builds follow preview
releases only after that opt-in; existing saved settings and explicit
environment opt-outs are preserved. The host can check from Settings → App
updates. Designers see a notice but cannot install on the host.

The candidate does not offer **Download update** for an unsigned preview. A notice
appears only when `update-manifest.json` verifies with the pinned public key.
The installer hash in that manifest is what the download must match. The
`.sha256` file next to the release is not that check. The release feed can be
redirected, and `github-actions[bot]` is not proof of who published a release.
A missing manifest, a bad signature, an expired manifest, an offer below the
signed minimum, or a hash mismatch shows no notice. A shop running a version
below that signed minimum is shown the newer release as a required update. Finish active work before
installing. Do not uninstall or remove the data folder. Refresh designer
browsers afterward. They do not reinstall or rejoin.

A missing manifest is never permission to execute an installer. A bad signature
never falls back to a manual preview. See [Update signing](update-signing.md).

## OUTPUT waitlist

The [waitlist](https://output.jeezlabs.io/waitlist) is available without a linked account. Choose **Make work for other shops** or **Both** to add up to three materials. A shop can offer its printable widths, approximate unreserved lengths and an optional team size range. The profile starts unchecked. Only include it if the shop wants OUTPUT to suggest work. Joining does not send an order, start a live inventory feed or publish a listing.

For a safe demo, open the form, preview an example roll and leave without submitting. Use the [sample PDF](../examples/eznest-first-nest.pdf?raw=1) for the nesting demo. Do not add a real material or confirm stock use on an active host.

## Launch checks

- [x] The public site links to rc.11 for Windows and Apple Silicon Mac. Both downloads matched their release checksums on 2026-12-29.
- [x] The sample produced two panels, two through cuts and four kiss cuts on a 12 inch printable width in an isolated rc.11 source run.
- [x] The deployed OUTPUT form showed the selected roll with consent unchecked and allowed manual material entry. A separate isolated database rehearsal covered an accepted submission, a retry, a declined profile and invalid input.
- [ ] Confirm a real consenting pilot shop receives a reference and the private waitlist contains a single corresponding record. Do not publish shop information.
- [ ] Verify the public download page offers the sample file.
- [ ] Before a new release, verify final main CI, clean Windows acceptance, publisher signatures, Mac notarization, the signed manifest and both published artifacts. Follow [the release process](automatic-release.md).

## Honest testing scope

Start with a copy of a real job. Review piece count, dimensions, existing bleed,
and cut names/colors in the exported PDF and the shop's RIP before printing.
ONYX on the separate shop PC and physical cutting have not been certified by this
launch preparation. Send support and feedback to [eznestby@ezdesignstx.com](mailto:eznestby@ezdesignstx.com).
Feedback should contain the version and error text; customer files stay private.
Do not present illustrated savings as measured results.

## Nest 693 shop hotfix verification

The exact local PDF imports as 31 pieces with 33 original cut paths. Four clipped
print fills reuse a cut-like spot name; preparation keeps their paint only after
proving an independent cut owner. Forty focused regression tests and the packaged
Windows import passed. The test nest/export used a 51.5-inch width and 34.68-inch
length, with all cut names, operations, tints and path lengths retained. The source
hash is unchanged. Two print-only pieces and one pre-existing crossing cut pair
remain review items. The exported PDF renders in Poppler; Illustrator and ONYX
were not exercised for this hotfix. Do not claim print/cut certification.
