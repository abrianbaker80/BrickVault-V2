# Operate the M4 marketplace simulator

Sign in to Workbench. **Order discovery** shows when the received-order lists were last checked, how many orders await contents, and the next eligible request under the shared allowance. **BrickLink inventory** links to inventory reconciliation, dated lot observations and the publication journal. The development server runs the backend. Each automated simulator connection requires an explicit loopback target.

## Collect orders and reconcile inventory

Use the following commands with the instance's state directory and the port of the fictional store. Supply a numeric port between 1024 and 65535. The examples use a daily allowance of 200 calls, including 40 reserved for orders.

```sh
python scripts/foundation/manage.py configure-marketplace-admission --state STATE --daily-limit 200 --order-reserve 40
python scripts/foundation/manage.py configure-order-discovery --state STATE --simulator-port PORT --interval-seconds 60 --collect-contents
python scripts/foundation/manage.py configure-inventory-reconciliation --state STATE --simulator-port PORT
```

A completed discovery checks both filing lists. With content collection enabled, the worker fetches the order header and item batches, then revisits open and historical orders. The shared admission record survives restart and covers individual requests. Inspect UTC-day usage, rolling usage, the order reserve, cooldown, and outstanding reviews in Workbench. A notification ID can prompt discovery. A canonical read requires a positively observed order. Existing list-only schedules retain their mode. [Order discovery](m4-order-discovery.md) · [Order revisions](m4-order-revisions.md)

From **Inventory reconciliation**, request a full check or enter one lot ID. A complete check validates the simulator's explicit six-scope index, unique IDs and available/stockroom-A lists. The other four scopes remain identified in the index. Targeted evidence distinguishes a verified missing ID from an unavailable or malformed response. A partial collection preserves unknown totals. Request history and lot results are paginated. The separate two-scope historical view retains its original meaning. [Dated inventory observations](m4-inventory-observations.md)

## Prepare and review a listing change

Open a backed offer in **Receiving** and select **Manage simulator listing**. Choose a listing action, enter the buyer-visible terms and reason, then confirm the reviewed request. Each client command has a replayable receipt. A stale preview requires a new review. Enable the fictional publisher for that instance to process approved requests.

```sh
python scripts/foundation/manage.py configure-publication --state STATE --simulator-port PORT
python scripts/foundation/manage.py disable-publication --state STATE
```

The instance pins the simulator identity during commissioning. Preflight, the conditional write and subsequent readback must identify that store, including after a restart. The journal separates the original request, the store attempt and the observed result.

A quantity adjustment sends a signed delta. A terms-only change sends the selected fields. Physical inventory cost, public description, private remarks, price, tiers and stockroom placement retain their distinct meanings. A withdrawal takes the observed quantity to zero. Delete requires an identified retained, empty stockroom listing with no active buyer demand. A create binds only after its returned inventory ID and fresh, uncontested store evidence agree. The qualification uses four distinct configurations of one used set. [Set listing evidence](m4-set-lot-readback.md)

A lost response, interrupted dispatch or possible consolidation blocks further writes. Acknowledging an uncertain outcome records the operator's reason. Request a fresh read to check for an attributable result. To close an unattributed effect in the simulator, first inspect the settled store, review the affected lots, and explicitly close the request. The worker checks the original store identity, order coverage, pending operations, write counter and inventory again. Any change invalidates the review. Closing preserves the original evidence, leaves ambiguous bindings for separate review and requires fresh approval for queued changes. The fictional store's settlement checkpoint is specific to this test environment. [Publication design](../architecture/Inventory-and-BrickLink.md)

## Recover a restored instance

Activating a verified restore disarms the publisher and expires earlier previews. Compare the retained original instance and the restored data. Stop the former publisher and its transport. Start the restored service, inspect outstanding orders, and qualify the simulator before re-enabling publication.

```sh
python scripts/foundation/manage.py qualify-restored-publisher --state STATE --simulator-port PORT --prior-publisher-stopped --reason "Reviewed the original publisher and drained its transport"
python scripts/foundation/manage.py configure-publication --state STATE --simulator-port PORT
```

The recovery receipt identifies the restore generation, simulator, write counter, order sweep and inventory digest. Requests queued in the snapshot are permanently superseded. Possibly sent attempts retain their fence. The milestone drill backs up a queued request, lets it take effect, restores the older database, and verifies that only a new authorization can send again. [Recovery cadence](m2-hosted-backups.md)

Activation carries forward the original instance's current call policy, recent calls and cooldown when the retained database establishes continuity. If recent call history is unavailable, Workbench shows a 24-hour hold and requires the operator to confirm the current limit and order reserve. Verify the intended store allowance before entering its values.

```text
python scripts/foundation/manage.py configure-marketplace-admission --state STATE --daily-limit LIMIT --order-reserve RESERVE --confirm-restored-policy
```

Confirming policy leaves the full 24-hour hold in effect. Once the hold expires and the policy is confirmed, reads can resume. Listing changes also require a successful fresh store read. A newly activated portable recovery requires its own confirmation.

If Workbench saved a command whose receipt is missing after restore, open **Publication journal** and inspect its original terms. After qualifying the restored simulator, request a fresh full inventory reconciliation. Review the observed lots, enter your reason, and close the saved command. The receipt preserves the original command, the dated inventory evidence and the unknown store outcome. Any subsequent listing change needs a new authorization.

## Provider qualification

The separate real-store shadow used the registered connection and a read-only V1 inventory snapshot. Its receipt and differences stay in private custody. V1 remains the sole real publisher. Buyer-visible set configuration evidence remains tracked separately. [Provider comparison](m4-provider-shadow.md) · [M4 integration](https://github.com/abrianbaker80/BrickVault-V2/issues/83) · [Set variants](https://github.com/abrianbaker80/BrickVault-V2/issues/56)
