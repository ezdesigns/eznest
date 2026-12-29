# Shops and invitations — same-network pilot

Choose one always-on host PC for the shop. Its existing material database stays
the single source of stock. Designers open that host in a browser. Each member
has a separate working job and shares the shop inventory.

On first run, finish the welcome introduction, then choose **Create a shop** or
**Join a shop**. Creating a shop names it on this host without replacing
materials, changing cut/print settings, opening a firewall, or connecting
OUTPUT. The shop name appears in the header. **Join a shop** takes a designer
to the host's network address.
**Use this PC for now** allows a local trial without creating a shop and remembers
that choice in this browser. Open **Your shop** later to create or join one.

OUTPUT is optional. Use the shop name in the header to invite designers.
The OUTPUT status dot is separate from local shop access.

For a Windows shop host, explicitly select the startup and shop-network options
during host installation. On first launch it stays on loopback until a shop or
legacy PIN exists. Create the shop locally, then have the administrator restart
the host. The shop button shows the host address once LAN mode is running. A
local-only installation does not automatically convert into a service or move
its stock; migration needs a separate reviewed workflow. No port forwarding.

On the host, select the shop name → **Invite someone**. A teammate opens the
displayed address and enters their name and invitation. Codes expire in 15
minutes and work once. Each visit renews that browser's sign-in for a year.
Host restarts preserve access. Signing out ends that browser session.
**Remove access** revokes that member immediately. **Cancel unused invites**
invalidates outstanding codes. There is a 100-member pilot cap.

## Restore an existing member

1. Reopen the same shop address in the original browser profile. If asked to
   join again, choose **Already joined? Restore access**, enter your name and
   click **Request access**. Leave the page open. The request lasts 15 minutes.
2. On the host, click the shop name and check **Access requests**. Click
   **Refresh requests** if needed. Confirm the request directly with the designer
   before selecting their existing member record and clicking **Restore access**.
3. The designer's browser reconnects to that member's saved job. A fresh invite
   would create a different member with a separate workspace.

## Shared inventory

Members see the same materials, reservations, and confirmed usage. Existing
transactional revision checks reject stale edits and duplicate consumption.
Members can change stock. Only the host can manage people and shop settings.
Each member's uploads, drafts and active layout stay in their own workspace on
the host. Two tabs signed in as the same member open the same job.

An existing PIN installation keeps working until a shop is created. Once created,
legacy PIN sessions no longer grant access, so removing a member cannot be bypassed
with an old shared PIN. Invite teammates again. The old PIN file is not deleted.

## Security and privacy

Invitations use 80 random bits and are consumed atomically. Session tokens use
256 random bits. The shop stores hashes of invitation codes and session tokens
in `shop-members.sqlite3`. The browser keeps its session token in an HttpOnly,
SameSite=Strict cookie (Secure under HTTPS). Each address
is limited to a few join attempts. Failed attempts are also counted for the
whole shop. A valid invitation from another address is still accepted. Sessions
expire and are checked against live membership on each request. State changes
retain same-origin checks. Names are display labels, not verified identities.
Host users are administrators under the app's existing loopback trust model.

Use a trusted shop network; configure the existing HTTPS support to protect
invites and session cookies in transit. HTTP does not protect them from a network
observer. This design follows OWASP's [single-use token guidance](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html)
and [session guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).
It is not a public Internet login service.

Future remote locations need a hosted identity/invitation service plus an
authoritative stock allocation/synchronization protocol. Stable shop/member IDs
provide an extension point; this pilot makes no cloud sync or offline-write claim.

## Validation before rollout

Automated tests cover one-use races, expiry, cancellation, revocation, logout,
hash-only storage, limits, host-only administration, origin checks, legacy-PIN
bypass prevention, two authenticated clients reading one inventory, stale stock
edits, and first-run/join screens. Browser tests use synthetic
data and a separate test server; simulated remote requests are not a second-PC test.
Before rollout, test host plus a real second PC, host restart, Private-profile
firewall access, HTTPS, and disconnected/reconnected stock reads. Do not deploy
this draft over a working shop installation before those checks.
