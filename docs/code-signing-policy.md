# Code signing policy

eznest is published from https://github.com/ezdesigns/eznest under Apache-2.0.
The planned free Windows signing provider is SignPath Foundation. Approval is
pending; current unsigned testing previews do not carry a trusted publisher
signature. This page will identify the approved provider once enrollment is done.

The repository owner, [ezdesigns](https://github.com/ezdesigns), is responsible
for release approval. Contributors submit pull requests for review. The owner
must confirm the actual authorized reviewer and signing-approver roster with
SignPath before activation. Signing is restricted to reviewed release source on
GitHub-hosted runners and the protected release environment. Private signing
keys are never distributed with eznest or stored on shop hosts.

Only eznest's app and installer are submitted for signing, not customer artwork,
jobs, stock databases or other shop files. See [installer privacy](../installer/privacy.txt)
for optional counter reporting, OUTPUT connections and update checks.

Public counter sharing can be disabled during Windows installation or later
on the host in Settings > Public nest counter. The local shop count continues
working. OUTPUT activity sharing and update checking have separate controls.
