# Azure Artifact Signing for Windows releases

Windows releases can be code-signed with Microsoft Azure Artifact Signing (the service formerly called Trusted Signing). The GitHub Actions workflow uses OpenID Connect. It does not store an Azure password or a signing certificate.

Signing is optional. Pull request and manual builds stay unsigned and succeed, the same as today, when these values are not set. A version tag or an automatic release still refuses an unsigned installer.

When the values are set, the release job signs `eznest.exe`, packages that signed app into `eznest-setup.exe`, and then signs the installer. Checksums are written after the installer is signed.

Artifact Signing certificates last only a few days. The app and the publish check compare the certificate subject (the publisher name), not a thumbprint. A new certificate from the same profile keeps working. A different subject does not.

The workflow uses `azure/login` and `azure/artifact-signing-action`. That action is the current name of `azure/trusted-signing-action`.

## What you do in Azure

Use a paid Azure subscription. Artifact Signing is not available on a free subscription.

1. Register the `Microsoft.CodeSigning` resource provider on the subscription.
2. Create an Artifact Signing account on the Basic tier, in a region the service supports. The account name is what you will store as `ARTIFACT_SIGNING_ACCOUNT`.
3. Give yourself the Artifact Signing Identity Verifier role if the portal will not let you start validation.
4. Complete identity validation in the portal. Choose individual, or an organization named Ez Designs. Use Public Trust. The certificate subject preview is the publisher name you will pin later. Validation is finished only when its status is Completed.
5. Create a Public Trust certificate profile on that account. The profile name is what you will store as `ARTIFACT_SIGNING_PROFILE`. Copy the endpoint URI for the account's region into `ARTIFACT_SIGNING_ENDPOINT`. It is an `https` address ending in `.codesigning.azure.net`.
6. Create an app registration in Microsoft Entra ID. Do not create a client secret. Add a federated credential:
   - Issuer: `https://token.actions.githubusercontent.com`
   - Audience: `api://AzureADTokenExchange`
   - Organization: `ezdesigns`
   - Repository: `eznest`
   - Entity: Environment
   - Environment name: `eznest-release`

   The resulting subject is `repo:ezdesigns/eznest:environment:eznest-release`.
7. On the certificate profile, assign that app registration the Artifact Signing Certificate Profile Signer role.

Microsoft's setup guide is the Artifact Signing quickstart. The action's OpenID Connect notes are in the `azure/artifact-signing-action` repository.

## What you add in GitHub

Add these on the existing `eznest-release` environment. The Windows release job uses that environment, so one federated credential covers every release tag. Pull request jobs do not use the environment.

Secrets:

| Name | Value |
| --- | --- |
| `AZURE_TENANT_ID` | Directory (tenant) ID of the app registration |
| `AZURE_CLIENT_ID` | Application (client) ID of the app registration |
| `AZURE_SUBSCRIPTION_ID` | Subscription ID that owns the Artifact Signing account |

Variables:

| Name | Value |
| --- | --- |
| `ARTIFACT_SIGNING_ENDPOINT` | Endpoint URI for the account region |
| `ARTIFACT_SIGNING_ACCOUNT` | Artifact Signing account name |
| `ARTIFACT_SIGNING_PROFILE` | Certificate profile name |
| `EZNEST_SIGNING_PUBLISHER` | `subject=` plus the certificate subject from the validation preview |

Set all six Azure names, or none. A partial set fails the release instead of publishing an unsigned installer. Leave them unset until the account is ready. Pull request checks then keep producing an unsigned installer.

`EZNEST_SIGNING_PUBLISHER` can be unset while you are only building. Publish still stops until it is a subject pin and the installer signature matches it.

There is no client secret and no certificate file to paste.

## What stays the same without those values

The Windows test build, the installer build, and the local install, update, and uninstall check do not log in to Azure. They do not read a certificate password. An unsigned installer is still installed on the disposable runner.

A shop that is not on a signed build still updates by installing the setup file directly. Signed automatic update continues to require a recorded publisher, a valid signature, and the separate signed update manifest.
