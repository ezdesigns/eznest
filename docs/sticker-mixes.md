# Saved sticker mixes

Open **Fill spare space**, add sticker files, and check the designs to include.
Each design has a **Maximum this run**. **Maximum extras this run** caps the
whole mix. The filler takes turns between designs; it can use another design
when a larger one does not fit. These are maximums, not guaranteed quantities.
It does not extend the main print's length or change the required placements.

Under **Save this mix for the shop**, name the mix and optionally choose
**Add automatically for this material**. Only explicitly saved artwork enters
the shared library. Teammates on this host can select it under **Saved shop
mixes**. Private uploaded jobs stay separate. Nothing is sent off the host.

An automatic mix is loaded after a new job upload, or when selecting its
material with no stickers loaded. It never starts nesting. Existing jobs and
manually chosen stickers are not replaced. **Don't add a mix automatically**
applies to the current job; **Clear stickers** also prevents it being added
back to that job. The choices and limits survive refresh with the private draft.

For several sizes of a giveaway sticker, add separately prepared versions and
choose their limits. Original physical size, artwork, bleed and cut paths are
retained. This version does not generate sizes, shrink artwork, create cuts, or
infer legibility. Customer stickers remain at their exact imported size.

Mixes are material- and format-specific. PDF/AI and SVG cannot be mixed. A
saved mix can contain up to 100 designs; a run supports existing app quantity
limits. A grouped piece stays together, and its constituent sticker count counts
toward the overall maximum. Counts are per run, not remaining customer order
quantities. Loading, nesting and saving a mix do not deduct shared inventory or
mark stickers as printed. Cross-job order reservations are not part of this feature.

Optional PDFs with conflicting cut-spot definitions or output profiles are left
out before nesting, with a reason in the result. Required jobs are never removed
by this check. No color conversion, spot renaming or bleed repair is performed.
Use a compatible prepared sticker version to include it in that mix.

The host stores presets in `sticker-library/mixes.sqlite3`, with immutable local
artwork copies alongside it, outside the installation folder. Updating the app
must preserve this data directory. Loading a mix copies its sources into the
requesting designer's workspace without replacing their draft or current nest.
Preset updates check revisions so another designer's changes cannot be silently
overwritten. At most one automatic preset exists per material and file format.

Tests cover exact PDF export equivalence after a library round trip, unchanged
source bytes and geometry, material matching, changed-source rejection,
concurrent preset revisions, multiple designers, bounded mixed quantities,
grouped pieces, multiple print sections, and browser draft/automatic loading.
