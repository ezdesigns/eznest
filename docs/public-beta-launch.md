# Free public testing launch — rc.11 candidate

## What shops receive

Ez Nest runs locally on Windows. Install it on one shop host; designers join that
host in their browsers and share its materials. Each designer keeps their own
job. A separate installation creates a separate local shop. No OUTPUT account
is required to nest. OUTPUT connection and activity/capacity sharing remain
separate opt-ins. Do not change an existing shop's data directory during an update.

## Updates

Code changes do not immediately change installed shops. A versioned release must
pass tests and installer acceptance, then be published. New Windows installs do
check for a signed update. Preview builds follow preview releases when the
test channel is on, which is the default for a pre-release version. A saved
opt-out and `EZ_NEST_UPDATES=0` stay off. Copies that already saved updates
off stay off. The host installs from Settings → App updates. Designers see a
notice but cannot install on the host.

The shop does not offer **Download update** for an unsigned preview. A notice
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

## Print Elsewhere

The app opens https://output.jeezlabs.io/waitlist without sending artwork, job
names or nesting results. The form requests shop name and email. Joining is an
expression of interest, not a print order, payment, or consent to share inventory.

**Launch blocker observed 2026-12-09:** a synthetic POST to `/api/pilot` returned
503 (`Couldn't confirm your request`). The page alone is not evidence that the
waitlist works. OUTPUT's deployment owner must verify migration
`supabase/migrations/0027_pilot_inquiries.sql`, function
`public.pilot_inquiry_submit(jsonb)` and its service-role execute grant, and the
server's SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY configuration. Never copy secret
values into a chat or log. Check deployment logs privately for the exact failure.
After correction, submit a clearly labeled synthetic shop with a non-deliverable
example.invalid email, require HTTP 201 and the same UUID reference, retry the
same submission to verify idempotency, and verify the browser success message.
No customer data is needed.

## Release gates

- [x] Combine tested shop import and loading fixes (#109, #111, #118) with main's mask fix (#119).
- [x] Focused update/startup/signature tests: 64 passed before version bump.
- [ ] Full candidate CI and disposable Windows install/update/uninstall acceptance.
- [ ] Published rc.11 assets and independently checked final SHA256.
- [x] Owner approved unsigned rc.11 testing preview on 2026-12-09; manual installation only.
- [ ] OUTPUT waitlist returns persisted success in production.
- [ ] Landing deployed with the actual published version and verified download links.
- [x] Installer maintenance acceptance preserves members, drafts and inventory. The isolated Nest 693 hotfix was applied to the live shop without moving its data folder.

The repository's `docs/automatic-release.md` requires trusted signing for every
release, including release candidates. Neither platform's remaining release gates
are bypassed. Mac retains its separate signed/notarized acceptance
requirements; Windows testing does not certify Mac compatibility.

## Honest testing scope

Start with a copy of a real job. Review piece count, dimensions, existing bleed,
and cut names/colors in the exported PDF and the shop's RIP before printing.
ONYX on the separate shop PC and physical cutting have not been certified by this
launch preparation. Feedback should contain the version and error text; customer
files stay private. Do not present illustrated savings as measured results.

## Nest 693 shop hotfix verification

The exact local PDF imports as 31 pieces with 33 original cut paths. Four clipped
print fills reuse a cut-like spot name; preparation keeps their paint only after
proving an independent cut owner. Forty focused regression tests and the packaged
Windows import passed. The test nest/export used a 51.5-inch width and 34.68-inch
length, with all cut names, operations, tints and path lengths retained. The source
hash is unchanged. Two print-only pieces and one pre-existing crossing cut pair
remain review items. The exported PDF renders in Poppler; Illustrator and ONYX
were not exercised for this hotfix. Do not claim print/cut certification.
