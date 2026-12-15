# Windows signing with SignPath

This integration is prepared, not activated. SignPath Foundation has not yet
approved eznest and no production signing key is installed. Do not describe an
unsigned CI artifact as a signed public release.

## Owner setup

1. Apply at https://signpath.org/apply for the public Apache-2.0 project
   https://github.com/ezdesigns/eznest. Include the Windows releases and
   https://eznest.jeezlabs.io. Describe eznest as a local print-shop nesting tool
   with optional counts-only reporting. There is a reporting opt-out in the
   Windows installer and Settings; the local counter always works.
2. Confirm the current maintainers/reviewers and the release approver. All need
   MFA. The repository owner approves releases; do not invent other approvers.
   Publish a link to the [code signing policy](code-signing-policy.md) on the
   landing/download pages. Only after approval add SignPath's required credit.
3. Install the SignPath GitHub App for **ezdesigns/eznest only**, review its
   requested permissions, and connect the project to the GitHub.com trusted
   build system. Use GitHub-hosted runners. Request a release signing policy
   requiring a maintainer's approval; PRs never get signing access.
4. Configure two artifact configurations named `eznest-app` and
   `eznest-installer` using `installer/signpath/app.xml` and `installer.xml`.
   Both enforce the product name, company and release version. Only eznest's
   own binaries are signed; bundled upstream libraries retain their licenses.
   SignPath validates these configurations as part of project onboarding.
5. Protect GitHub environment `eznest-release` with required reviewers and
   trusted main/version-tag restrictions. Put `SIGNPATH_API_TOKEN` there as an
   environment secret with submitter-only permissions. Do not put it in chat,
   source, a shop PC, or repository-wide secrets. Set environment variables
   `SIGNPATH_ORGANIZATION_ID`, `SIGNPATH_PROJECT_SLUG`,
   `SIGNPATH_SIGNING_POLICY_SLUG` and `EZNEST_SIGNING_PUBLISHER` (the exact approved
   certificate thumbprint and subject as described in update-signing.md).
   `eznest-ci` is the unsigned CI environment; it must have no signing secrets.
   Keep the publisher pin also available to the release/resume jobs.
6. On an owner-controlled computer **that does not run the shop**, follow
   [update-signing.md](update-signing.md) to generate the independent offline
   manifest key. Commit only its public key in a reviewed change. The current
   `PLACEHOLDER` deliberately prevents release notices. Update the test that
   currently asserts PLACEHOLDER to assert the approved public key, while
   retaining the rejection of test keys and all invalid-signature tests.

## Release sequence

The ordinary PR/manual Windows job remains unsigned and runs fresh-install and
maintenance-install tests with synthetic data. Release jobs enter the protected
environment, require its configuration, and then:

1. Build the app with version/product metadata; upload its unsigned EXE as a
   GitHub artifact. SignPath verifies its build origin and signs it.
2. Verify the signed app against the approved publisher, write its public
   thumbprint into the packaged `update-publisher.txt`, then compile Inno Setup.
3. Upload the setup artifact for the second SignPath request. Verify the returned
   installer, then regenerate SHA-256, manifest and BUILD.json from those final
   bytes. Existing release signature guards stay enabled.
4. Install those exact bytes on the disposable Windows runner. Test maintenance
   installation with the saved reporting opt-out, original shop identity,
   memberships, saved jobs and inventory. Run the separate local-user acceptance.
5. Complete the existing Mac signing/acceptance gates. This Windows integration
   does not waive the dual-platform release requirements or environment approval.
6. The owner creates the approved version tag. Cancel obsolete queued release
   attempts only after checking that no publication is underway. Never approve
   an old rc.12 artifact as the new sticker-mix/privacy build.
7. Sign the final unsigned update manifest offline, attach the signed manifest
   to the draft and resume the existing publication workflow. Verify the public
   download hash before switching the website link.

The first signed build requires a manual verified installation for shops using
unsigned previews. Future managed update and rollback still need the separate
two-version signed Windows acceptance in windows-updates.md. Do not distribute
a test certificate or disable a signature check to get past setup.

## Data and consent

`counter-sharing.json` is a separate preference in the existing data directory.
Changing it never resets `nest-counter.sqlite3`, changes jobs or edits stock.
The installer records a fresh-install default in `counter-sharing-default` under
the app directory; maintenance installs preserve that file and the shop override.
Explicit reporting opt-outs take precedence over inherited reporting-enable
flags. A transmission already in flight can complete; the worker checks consent
again before starting each new report. Re-enabling sends the cumulative count,
including nests completed while reporting was off. Historical public totals are
not removed when reporting is disabled.

SignPath requirements: https://signpath.org/terms.html
GitHub integration: https://docs.signpath.io/trusted-build-systems/github
