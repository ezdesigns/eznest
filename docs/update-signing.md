# Signing a shop update

The shop shows a download notice only when three things are true:

- Update checks are on for that computer (`EZ_NEST_UPDATES=1` and the saved setting).
- GitHub says the release was published by `github-actions[bot]`.
- The release contains `update-manifest.json`, and that file's signature matches the public key pinned in the app.

The manifest names the version and the SHA-256 of the installer or shop zip. The app trusts those fields only after the signature checks. When someone downloads the installer from the app, the app hashes that file and compares it with the hash in the signed manifest. It does not trust the `.sha256` file uploaded next to the installer.

Until `PUBLIC_KEY` in `update_manifest.py` is still `PLACEHOLDER`, every manifest fails this check and no shop sees a notice. That is intentional.

This signature is not the Windows Authenticode publisher signature. Authenticode is a separate check on the installer file. This file is the in-app notice check.

## Why this signature code

The check is Ed25519. The `cryptography` package is not already installed for Ez Nest, and adding it would put a large native library into every shop installer. The app instead uses the small Ed25519 sign and verify code in `update_manifest.py`. Tests compare it with the RFC 8032 test vectors. The private key is not in that file.

## What only the owner does

Do this on a computer that does not run the shop. Do not do it in GitHub Actions. Do not put the private key in this repository, in a pull request, or in CI unless you later decide to change that.

1. Generate a keypair outside the repository. These paths are examples:

   ```text
   python tools/sign_update_manifest.py keygen --private C:\secure\eznest-update.key --public C:\secure\eznest-update.pub
   ```

   The command prints the public key. It refuses to write the private key inside this repository.

2. In a reviewed change, replace `PLACEHOLDER` with that public key:

   ```text
   PUBLIC_KEY = 'the 64 hex characters the command printed'
   ```

   Commit the public key only. Leave `C:\secure\eznest-update.key` where it is. Do not copy the `seed` line into the repository, a workflow, or a shop computer.

3. When a release is ready, sign the exact installer or zip you will upload. Use the version from `version.json` with no leading `v`:

   ```text
   python tools/sign_update_manifest.py sign --private C:\secure\eznest-update.key --file C:\build\eznest-setup.exe --version 1.2.3 --out C:\build\update-manifest.json
   ```

   Use the shop zip path instead when that is the file hosts install. Add `--schema-change` only when the release changes the shop database. The app refuses those releases.

4. Check the manifest with the public key, then upload `update-manifest.json` with the release. Do not upload the private key.

   ```text
   python tools/sign_update_manifest.py verify --public C:\secure\eznest-update.pub --file C:\build\eznest-setup.exe --manifest C:\build\update-manifest.json
   ```

5. Publish the release from the GitHub Actions release workflow so the release author is `github-actions[bot]`. A release published by a personal login does not get a shop notice, even with a valid manifest. The workflow still must not receive the private key.

Shops that already opted in will see a notice on the next check after the pinned public key is in the build they are running and the signed manifest is on a newer bot-published release.
