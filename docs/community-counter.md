# Shop nest counter

The small line below the workspace shows completed nests across everyone using the same host.
Tracking starts when this version first runs; old layouts are not backfilled.
A successful new layout counts once. Try tighter fit, retrying delivery, saving,
refreshing, and reopening a saved result do not add another completion. A stopped
search counts only if the user keeps a valid result. This is not a print count.

`nest-counter.sqlite3` lives in the existing data directory, outside app payloads.
It has its own random installation ID and run-ID deduplication records; no
customer, artwork, job geometry, material or inventory fields. No expiration or
reset control is provided. App replacement and rollback preserve this file just
like shop data. Back up the whole data directory when moving the host. Do not run
two hosts from a copied data directory: they retain the same identity. Separate
new hosts represent separate counters. Uninstalling/deleting shop data is not an
update and can destroy local history.

## Automatic public total

The welcome, installer and privacy screens disclose reporting. The Windows
installer offers a sharing checkbox. The host can change it later in
Settings > Public nest counter; changes save immediately. There is no OUTPUT
account, pairing or stock-sharing requirement. Turning sharing off stops future
reports, not local counting or reports already in flight. Previously reported
totals are not deleted. Re-enabling shares the current cumulative total.
Reports contain exactly `schema: eznest-count/1`, a random UUID `installationId`,
and cumulative integer `completedNests`. They go to
`https://output.jeezlabs.io/api/community/eznest`. The website shows the aggregate
only. The identifier is pseudonymous, not unidentifiable; ordinary hosting logs
can see request IPs. No artwork, filenames, customer details or stock are sent.

Existing `EZ_NEST_OUTPUT_UPLOADS=0` and explicitly revoked OUTPUT reporting
choices remain respected. Source development (`EZ_NEST_DEV=1`) never reports.
This does not enable or change OUTPUT activity/stock sharing or account linking.
The local-only launcher's default OUTPUT-off mode permits counts, while still
respecting saved privacy choices and inherited opt-outs. An owner can explicitly
set `EZ_NEST_COUNTER_UPLOADS=1` to enable counts alone without changing those
activity settings; `0` disables reporting. A saved counter-sharing opt-out
always wins over an inherited enable flag. `counter-sharing.json` is a separate
preference in the existing data directory, preserved through app replacement.
Development and shop-test modes never
report, including when they inherit the counts-only enable flag.

One host reports for all designers. Networking runs outside nest/job locks;
offline failures retry with backoff, retaining the local count. Cumulative
reports drain at most 500 unacknowledged completions per attempt. The receiver
keeps the maximum per installation, so lost responses and retries cannot inflate
the total. Public counts are self-reported, not proof of production or revenue.
Rate limits reduce abuse but cannot authenticate an unpaired open-source client.

The receiver requires OUTPUT migration 0038 and its matching API deployment.
The landing proxy must be deployed separately. Failed aggregate requests hide
the website number instead of displaying a fabricated zero. Until those are
live the local counter continues working. No jobs or inventory are migrated.
