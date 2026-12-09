# Compare a real store with V1

M4 uses a separate, one-time reader for the provider qualification. It runs on the registered client, outside the simulator instance. V1 remains the sole publisher. The comparison records evidence for the account and observation window inspected.

## Provider contract reviewed December 9, 2026

| Operation | Documented behavior | Qualification consequence |
| --- | --- | --- |
| Authenticate | Store API uses OAuth 1.0, HMAC-SHA1, and tokens issued for a registered client IP. | Use the existing authorized client. Keep keys, token secrets, and reports in private custody. [API authentication](https://static.bricklink.com/alpha/default/api_wiki.html) |
| Read inventory | Available, stockrooms A/B/C, unavailable, and reserved are separate status filters. Per-lot inventory IDs distinguish listings. | Read each status explicitly. Compare quantities, reported prices and descriptions by ID. A failed scope has unknown coverage. [Inventory list](https://www.bricklink.com/v3/api.page?page=get-inventories) |
| Read orders | Received orders default to unfiled. Both filing scopes support reads across statuses. Items are returned in batches. | Compare filed and unfiled separately. A filing change can move an order between responses. [Orders API](https://static.bricklink.com/alpha/default/api_wiki.html) |
| Notifications | An event can prompt a canonical read. Delivery is incomplete. | Continue full sweeps and revalidation when there is no notification. [Get notifications](https://www.bricklink.com/v3/api.page?page=get-notifications) |
| Write inventory | An update specifies a signed quantity delta. A create can consolidate. The HTTP result and the response envelope convey distinct evidence. | Count actual wire attempts. Qualify lost responses and ambiguous identity off-store. Keep real writes separately gated. [Update inventory](https://www.bricklink.com/v3/api.page?page=update-inventory) · [API change log](https://www.bricklink.com/v2/api/welcome.page) · [Error handling](https://www.bricklink.com/v3/api.page?page=error-handling) |
| Shared allowance and retention | The published default allowance is 5,000 requests per day. The terms address reasonable volume, reasonable retention and member data. | Establish the actual shared headroom before running. Private reports contain IDs and names of fields that differ. They omit raw descriptions, prices, credentials and buyer information. [Store API terms](https://www.bricklink.com/helpLang.asp?helpID=2216&viewType=shop) |

The public registration and API materials reviewed here identify the registered-store service. They do not establish a sanctioned test store, a provider idempotency key, a complete change feed or an atomic snapshot across multiple requests. A simulator pass cannot establish those guarantees. [Store API registration](https://www.bricklink.com/v2/api/welcome.page)

## Recorded comparison on December 9, 2026

The owner authorized one comparison with at most ten GETs. The registered V1 client authenticated successfully. A read-only database transaction established sufficient shared headroom before access, and the reader rechecked headroom before each provider call. Eight GETs returned usable responses across all six inventory scopes and both received-order filing lists. The unused allowance expired with this run.

The V1 quantity cache and linked inventory have no per-scope membership evidence for this comparison. The private receipt compares the combined store inventory with each source and identifies unmatched lots. Missing local fields remain unknown. Order-list reads establish provider access and filing coverage. V1 order rows and buyer details were outside the approved inventory reference. The receipt does not establish a global snapshot across sequential reads or authorize corrections.

The linked V1 inventory had no qualifying group for inspecting different box/manual variants of the same set. The buyer-facing check remains open until suitable listings and scoped access are available. [Buyer-visible set qualification](https://github.com/abrianbaker80/BrickVault-V2/issues/56)

## Run the bounded shadow

1. Identify the store and registered access point. Obtain the owner's approval for this read and allocate eight calls from the allowance shared with V1. Use a private directory accessible only to the operator. Leave the development guest's loopback-only network configuration in place.
2. Take a dated V1 reference. Record the registered V1 client's identity using `bricklink_shadow.client_fingerprint` with its consumer key and access token. The paired secrets are excluded from this fingerprint. Supply all eight scope names. Each known-complete scope contains the corresponding V1 rows in the shape below. An empty array means the source established an empty scope. Use `null` where V1 cannot establish coverage. Set the allowance window to the actual reservation.
3. Prepare the private credential document with the keys `consumerKey`, `consumerSecret`, `token` and `tokenSecret`. Use the credentials already authorized for this store and IP. Keep both private inputs outside the checkout.
4. When V1 has inventory without scope membership, supply its rows in an optional top-level `unscopedInventory` array. The reader compares those rows with the union of the six completed inventory reads. Duplicate IDs across scopes make that comparison indeterminate.
5. Run the command below. The tool reserves the reference for this run before its first request, and writes a receipt before each GET. The output path must be new. A failed, malformed, truncated, throttled or interrupted response stops the run. Review the partial receipt before assigning any new allowance.

```sh
python scripts/foundation/bricklink_shadow.py --reference /private/v1-reference.json --credentials /private/store-access.json --report /private/shadow.jsonl
```

An example of the reference format uses fictional data and a sample window.

```json
{
  "format": 1,
  "clientFingerprint": "<fingerprint of the registered V1 client>",
  "observedAt": "2026-01-05T12:00:00Z",
  "allowance": {"calls": 8, "startsAt": "2026-01-05T12:00:00Z", "expiresAt": "2026-01-05T12:10:00Z"},
  "scopes": {
    "available": [{"inventory_id": 17, "quantity": 2, "unit_price": "2.3400", "description": "Original box included"}],
    "stockroomA": [], "stockroomB": null, "stockroomC": null, "unavailable": null, "reserved": null,
    "unfiled": [{"order_id": 21, "status": "PAID"}], "filed": []
  }
}
```

For each scope, inspect the private receipt for IDs found on one side only, differing fields, unknown fields and missing reference coverage. Compare timestamps before attributing a quantity change. The command has no publication or inventory-adjustment operation. A seller API description and a buyer-visible listing require separate observations for the set-contents check. Record which configurations were actually witnessed. [Set listing qualification](https://github.com/abrianbaker80/BrickVault-V2/issues/56)
