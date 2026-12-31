# Jeez Labs insights preview

Both controls start off and are independent of the public counter, shop login, existing activity telemetry, and OUTPUT waitlist. Only an authenticated host session with the local request token can use the preferences endpoint. The app remains usable with reporting disabled.

Settings → Jeez Labs shows the fields and an example before enabling sharing. After activity it shows the latest daily summary. Times are UTC. Durations measure document preparation on the host, including upload for streamed imports. Counts describe operations, not unique jobs, printed sheets, shipped orders or revenue. Only completed results, failed searches, successful improvement outcomes, gang runs, exports and document preparation outcomes are instrumented. No crash dumps or raw exception strings.

Material and capability reporting uses the categories you select. No inventory export, pricing, brand, machine serial, operator, link to signup, job identifier or contact information is collected. A changed selection is sent as a replacement snapshot. An independent random ID per purpose allows repeated reports to be recognized. These IDs are pseudonymous. The network can observe IP addresses.

Disabling a choice waits for in-flight delivery, drops its local state and stops future reports. Re-enabling creates a fresh ID without backfill. Previously received data remains, so profile counts are estimates and may include prior opt-ins. Only the most recent seven UTC dates are eligible for diagnostics delivery. The operator report considers the last seven UTC dates and profiles submitted within 90 days. Those windows are not a deletion policy.

Development mode, shop-test mode and explicit OUTPUT-off take precedence. Until the service is approved the preview additionally requires EZ_NEST_INSIGHTS=1 on the host. This flag cannot opt in a shop. The HTTPS endpoint is fixed at output.jeezlabs.io/api/community/insights. Each pending bucket is retried at five-minute intervals. Review the privacy notice and retention policy before enabling a public rollout.
