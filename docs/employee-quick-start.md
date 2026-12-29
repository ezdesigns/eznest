# Ez Nest for designers

Ez Nest runs on one shop PC. Use a browser to nest a job, review the layout
and save a PDF.

## Open the page

Open the address your admin gave you, such as `http://SHOP-HOST:8765/`.
Bookmark it and use the same browser profile each time. Nothing to install
on the designer PC. Keep the host awake.

**First visit.** Enter your name and your own invitation code. It works once
and expires in 15 minutes. Older shops without a shop name use their existing PIN.

**Returning to a named shop.** Each visit renews your sign-in for a year.
Closing the browser or restarting the host keeps it. If you see the join screen
again, choose **Already joined? Restore access**, enter your name and click
**Request access**. Leave the page open while the host confirms your existing
membership. That reconnects you to your saved job.

`materials.sqlite3` stays on the host. Do not copy it, and do not open it from a shared drive.

Everyone opens the same host address to share stock. Opening `localhost` on
your own PC points to a different installation. The Inventory view refreshes
about every ten seconds while visible; editing pauses the refresh. Stock use
requires **Reserve for this job**, then **Confirm material used** after use.
Each member has a separate working job. Use your own sign-in to see your draft.

The rolls most recently chosen by anyone in the shop appear first. Roll labels
show both the physical width and the width you can print on. Choosing a roll
does not deduct stock. When you load a new roll, select **Replace roll** and
confirm its full length; pending reservations stay attached and are still held.
Click the shop name to see everyone who has joined. Only the host can invite
people or remove their access.

## Each job

1. Export a PDF with artwork, bleed and vector cut lines using the shop's cut
   names. Keep your original file.
2. Upload the PDF, choose the material, keep **In-house** selected and choose
   the nesting effort. Click **Start nesting**.
3. Check the pieces, cut lines, width and length. Choose **Review and save**.
4. For a test, choose **Browser download** and save outside any watched print
   folder. Open the PDF and check the result.
5. For production, use **Default print folder** only when the shop has set up
   that destination. Check the job in ONYX or your shop's RIP after saving.

## If the page will not load

The host PC is probably off or asleep. Do not reserve material for the job.
Tell the admin, and refresh the page later.

## If a send fails

Leave the layout on the page. Tell the admin. Do not start the job over unless
they ask you to.

## Updates

The admin updates the host once. You do not install anything. Refresh the
browser after they say the host is back.

## Privacy

You can nest and save without an OUTPUT account. The shop host manages any
OUTPUT connection and activity sharing. Your working job stays in your
workspace. On builds with sticker mixes, saving a mix shares its artwork
with the shop.

On builds with a **Public nest counter**, the host can turn off reporting in
Settings. Reporting sends the total, a random installation ID and a format
version. No artwork or stock is included. Local counting continues either way.

## For the admin

Designer PCs only open the host address. Install Ez Nest on the host:

1. On the host, open `http://127.0.0.1:8765/web`.
2. Finish the welcome screen, choose **Create a shop**, and enter its name.
   Existing materials stay in this host's inventory.
3. Start the host with **Shop network** enabled. A configured startup task with
   `--lan` needs a restart after the shop is created. Saving a preference does
   not open the listener; see [shop invitations](shop-invitations.md).
4. Open the shop name → **Invite someone**. Give each employee the displayed
   address and a fresh invitation. Employees only need their browser.
5. Optional and recommended: configure local HTTPS. On plain HTTP, someone who
   can watch the shop network can copy a signed-in browser's session. See
   [Security](../SECURITY.md).
6. Connecting to OUTPUT is optional and separate from local shop membership.

Shop network has to be on or other PCs cannot open the page. Creating a named
shop replaces legacy PIN access with individual invitations; invite the
existing employees again.

**Stock database.** `materials.sqlite3` stays on the host. Only the Ez Nest
program on that PC should open it. Do not put the data folder on a shared
drive, and do not copy the database to a designer PC.

**Unsigned preview.** Compare the installer's SHA-256 with the checksum from
the same [release](https://github.com/ezdesigns/eznest/releases) before running
it. If it differs or Windows shows an unexpected warning, stop and ask the admin.

**Firewall.** If Windows asks whether to allow eznest through the firewall,
allow private networks only. When **Shop network** is checked, setup adds an
inbound rule named `eznest` for TCP port 8765 on the Private profile only.
By default that rule accepts the local subnet. To allow only the three
designer PCs, give them static addresses and pass them to setup as
`-LanPeers "10.0.0.11,10.0.0.12,10.0.0.13"`. Leave the Public profile closed,
and leave port 8765 off the internet.

**Data folder.** Setup limits `C:\ProgramData\eznest` to SYSTEM,
Administrators, and the `eznest-svc` account. Other Windows users cannot
replace the shop settings file.

**Uninstall.** Uninstall from Windows Settings, or run the uninstaller in
`C:\Program Files\eznest`. That removes the program, the `eznest` startup
task, the firewall rule, and the `eznest-svc` account (if Windows cannot
remove the account because it is still signed in, the account is disabled).
It also removes that account's folder permissions.

`%ProgramData%\eznest\materials.sqlite3` stays on the host.
`installer/uninstall-shop.ps1` leaves shop files in the data folder on disk,
and `installer/eznest.iss` only runs that script. It has no step that removes
`{commonappdata}\eznest`. Shop settings and the other files in that folder
stay with the stock database. The RIP hot folder and the files in it stay too.
