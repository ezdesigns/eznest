# Signing a shop update

A shop computer shows a download notice only when update checks are on and the release carries `update-manifest.json` signed by the public key pinned in the app. The signature is checked before the version, the installer fingerprint, the minimum version, or the expiry is trusted.

The signature is the only real control. Two things that look like checks are not:

- The release feed can be redirected with `EZ_NEST_RELEASE_API` or a `release-api` file in the shop data folder.
- Any repository's GitHub Actions workflow publishes as `github-actions[bot]`. That login is kept only as defense in depth. It must not block a signed release from an admin or from a dedicated release GitHub App.

This is not the Windows Authenticode check. Authenticode is a separate signature on the installer file.

Until `PUBLIC_KEY` in `update_manifest.py` is still `PLACEHOLDER`, every manifest fails and no shop sees a notice.

Hosts already running rc.11 keep that build's old unsigned notice until they install a build that contains this fix. Installing this fix is a separate step from publishing a signed release.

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

4. Sign that file offline. You can raise `minVersion` before signing to stop shops from being offered anything older, and you can change `expiresAt`. The signature covers those fields.

   ```text
   python tools/sign_update_manifest.py sign --private C:\secure\eznest-update.key --payload C:\secure\update-manifest-unsigned.json --out C:\secure\update-manifest.json
   ```

5. Check it, then attach `update-manifest.json` to the draft release. Do not attach the private key.

   ```text
   python tools/sign_update_manifest.py verify --public C:\secure\eznest-update.pub --file C:\secure\eznest-setup.exe --manifest C:\secure\update-manifest.json
   ```

6. Run the release publish job again. It publishes only when `update-manifest.json` is on the draft and the pinned key accepts it. If the file is missing or the signature fails, the release stays a draft.

7. Give release automation a dedicated GitHub App, and make that App the bypass actor for tag ruleset `29198431`. Admins currently own `v*` tags. The App creates the draft tag. It does not receive the update-signing private key.

Shops that have turned on **Settings > Automatically check for updates** then see a notice for a newer release whose signed manifest matches. The checkbox is saved on the shop computer. It stays off until someone turns it on. `EZ_NEST_UPDATES=0` forces checks off.
