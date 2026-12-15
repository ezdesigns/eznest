# Signing a shop update

A shop computer shows a download notice only when update checks are on and the release carries `update-manifest.json` signed by the public key pinned in the app. The signature is checked before the version, the installer fingerprint, the minimum version, or the expiry is trusted.

The signature is the only real control. Two things that look like checks are not:

- The release feed can be redirected with `EZ_NEST_RELEASE_API` or a `release-api` file in the shop data folder.
- Any repository's GitHub Actions workflow publishes as `github-actions[bot]`. That login is kept only as defense in depth. It must not block a signed release from an admin or from a dedicated release GitHub App.

This is not the Windows Authenticode check. Authenticode is a separate signature on the installer file.

Until `PUBLIC_KEY` in `update_manifest.py` is still `PLACEHOLDER`, every manifest fails and no shop sees a notice.

Hosts already running rc.11 or rc.12 keep that build's previous notice until they install a build that contains this fix. Installing this fix is a separate step from publishing a signed release.

## What only the owner does

Do the key and the signing on a computer that does not run the shop. Do not put the private key in this repository, in a pull request, or in GitHub Actions.

1. Create the keypair with the offline tool in this repository. These paths are examples. The tool refuses to write the private key inside the repository.

   ```text
   python tools/sign_update_manifest.py keygen --private C:\secure\eznest-update.key --public C:\secure\eznest-update.pub
   ```

2. Put the printed public key into `update_manifest.py` in a reviewed change, replacing `PLACEHOLDER`. Commit the public key only.

   ```text
   PUBLIC_KEY = 'the 64 hex characters the command printed'
   ```

3. Let release automation create a **draft** and an unsigned manifest artifact. It does not publish. A published release cannot be changed, so the signed file has to be attached while the release is still a draft. Download the artifact `update-manifest-unsigned`. It names the tag, the installer SHA-256, a minimum version, and an expiry.

4. Sign that file offline. `minVersion` must be the same as this release or older. When you omit it, it is this release's own version. The shop compares that signed value with the version it is running: if the running version is below `minVersion`, the notice marks this update as required. An offer whose own version is below `minVersion` is rejected, so do not set `minVersion` above this release's version. You can change `expiresAt`. The signature covers those fields. When you omit an expiry, the tool and the release artifact both use 180 days.

   ```text
   python tools/sign_update_manifest.py sign --private C:\secure\eznest-update.key --payload C:\secure\update-manifest-unsigned.json --out C:\secure\update-manifest.json
   ```

5. Check it, then attach `update-manifest.json` to the draft release. Do not attach the private key.

   ```text
   python tools/sign_update_manifest.py verify --public C:\secure\eznest-update.pub --file C:\secure\eznest-setup.exe --manifest C:\secure\update-manifest.json
   ```

6. Set `EZNEST_SIGNING_PUBLISHER` to `subject=<certificate subject>` before publish. Copy the subject from the certificate. Do not pin the thumbprint: Azure Artifact Signing replaces the certificate every few days, and the subject stays the same. Spacing and the order of the name parts do not have to match, and `S=` and `ST=` are the same state field. An older `thumbprint=...;subject=...` value is still accepted, and the thumbprint in it is not compared. Any other form is rejected, and if the value is unset, publish does not proceed. Run **Automatic dual-platform release** again with **Run workflow**, and enter the existing tag. That dispatch publishes the draft only when `update-manifest.json` is already attached, the pinned update key accepts it, and `eznest-setup.exe` itself carries that publisher's signature. A revocation lookup that cannot reach the certificate's revocation service is retried, then publish stops and the draft is kept. It does not create a tag. If a check fails, the release stays a draft. See [azure-signing.md](azure-signing.md) for the Azure account, the GitHub values, and how the app and installer are signed.

7. `v*` tags are covered by ruleset `29198431`, and only an admin can bypass it. This repository's workflow token will usually be refused if it tries to create the tag. Nothing in this change edits that ruleset. Either:

   - Add a dedicated release GitHub App and make that App the ruleset bypass actor. The App may create the tag. It must not receive the update-signing private key. Or
   - An admin creates the tag before publish. The workflow attaches the release to that existing tag and, on the later dispatch, publishes the draft.

   The public key in the app can stay `PLACEHOLDER` until you are ready to trust notices. Until then every manifest fails closed and no shop is offered a download.

Shops that have turned on **Settings > Automatically check for updates** then see a notice for a newer release whose signed manifest matches. The checkbox is saved on the shop computer. It stays off until someone turns it on. `EZ_NEST_UPDATES=0` forces checks off.

An rc.11 or rc.12 shop that already saved update checks on will still have them on after it installs this fix. That is safe on this build: a notice is shown only when the signed manifest checks out, and the public key is still a placeholder, so nothing is offered until you replace it.
