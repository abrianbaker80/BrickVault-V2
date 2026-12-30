# Build projects

Track W03 under [M8.5](https://github.com/abrianbaker80/BrickVault-V2/issues/99). This checkpoint covers saved plans and independent feasibility against received stock.

## Plan a build

1. In **Build projects**, choose **New project**. Name the build, set its priority and add optional notes. New projects start at 5. Priority runs from 1 to 10, with 10 first. Ties use the project name.
2. Search by number, name, variant, condition or color ID. Check the exact identity, source and condition before adding the item. Enter the total number required. Use one line per identity. Enter in the quantity field returns to search.
3. Save the project. Open it again after a reload. Compare the required, available and missing pieces by line. **Missing items only** filters the display. A bin link opens its recorded stock for inspection.
4. Use **Edit project** to revise the requirements, change priority or archive a plan. Open **Archived** to review or reactivate a saved plan. Check for the new revision and keep the old receipt.

A plan supports up to 500 distinct catalog entries, each requiring 1 to 1,000,000 units. Estimates use one consistent read of received stock. Each project is evaluated independently. Priority does not allocate pieces between plans. Two projects can both depend on the same unclaimed pieces.

Choose **Most covered first** to compare the fraction of required pieces available to each project. The percentage rounds down to a whole number. With eight of nine covered the score is 88%. Even one missing piece keeps a project below 100%. Ties and shared requirements use priority order.

Earlier draft priorities above 10 appear after the regular queue with **Review priority**. Choose a priority from 1 to 10 before editing. Exact retries and archiving an unchanged plan retain the recorded value.

## Check availability

Use fictional receipts for a part with a known color. Place six pieces in one bin and two in another. Put three more pieces from a second delivery in the first bin. Back an offer with three pieces in the first bin. For a project needing ten, expect six available in the first bin, two in the second and two missing. Place another two behind an offer. Refresh and check that six are now available across both bins.

Check a named build hold separately. An existing hold remains protected, even if its purpose matches the project name. Availability follows the receipt position's eligibility for a new hold. Exclude backing, holds, quarantine and customer reservations. Exclude positions with an unresolved shortage, customer priority, ineligible catalog record or an older catalog revision. Opening inventory is tracked separately and is outside this estimate.

Planning does not modify receipts, costs, reservations, offers or holds. Inspect a changed catalog record before using its new revision. If its physical identity changes, remove the requirement and choose the correct entry again. Earlier stock retains its recorded identity. An unchanged plan can be archived with obsolete entries intact. Reactivation requires current, eligible entries.

## Compare active projects

Give two active projects exact requirements for five and six of the same part when eight are available. Each project is covered individually. **Shared requirements** should show eleven required, eight available and three short. Follow the other project from the comparison. Search filters and the **Missing items only** display do not narrow this comparison.

Change one requirement to another color, archive a plan or make the total exactly eight. The shared warning should clear. A superseded catalog revision requires review and does not compete with the new revision. No calculation assigns pieces, releases a hold or changes a purchase.

## Verify recovery and conflicts

- Save from two browser sessions. A stale edit must fail without replacing the newer plan. Review the current revision before changing it.
- Lose a committed response, reload and retry under **Pending confirmations**. The original command returns the same project ID and revision. A new revision requires a distinct command.
- Check the migration from schema 59 in a disposable instance and retain the source as a rollback candidate. Schema 60 adds the append-only project history. Any changed revision, including an archive, requires preservation during migration.
- Exercise the browser scenarios in `build-projects.spec.ts` and the PostgreSQL cases in `BuildProjectTests.cs`. Check both desktop and narrow layouts.

## Remaining W03 work

Link authorized holds to specific projects and receipt positions. Resolve competing allocations and substitutions, verify wanted-list import and export, account for opening inventory and prove physical custody through return or consumption. Keep customer priority and explicit choices about existing holds throughout.
