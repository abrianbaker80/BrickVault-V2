# Read received order contents in Workbench

Open **Order discovery** in the signed-in Workbench and select a discovered order ID. The order page shows the latest read, any open review, and the accepted header and item batches. Select an earlier revision to see the quantities, descriptions, prices, and source lot references recorded at that time. An order can have a filing sighting before it has accepted contents.

## Collect a fictional order

Start the simulator on the machine running the development instance. Discover its orders once using the [order discovery instructions](m4-order-discovery.md). The following commands use the existing instance directory and a fresh UUID for each new read.

```sh
python scripts/foundation/order_simulator.py --port 49701 --contents baseline
```

From another shell run the installed collector against the same port.

```sh
request_id=$(python -c 'import uuid; print(uuid.uuid4())')
python scripts/foundation/manage.py read-order --state "$instance_dir" --simulator-port 49701 --order-id 71001 --request-id "$request_id"
```

In PowerShell, use `$request_id = [guid]::NewGuid()` and pass the instance directory in `$instance_dir`. Reuse that request ID to retrieve its original receipt after a lost response. A new request ID rechecks the order.

| Simulator contents | Evidence for order 71001 |
| --- | --- |
| `baseline` | Two lots of the same used set. Lot 41001 includes its box and printed instructions. Lot 41002 has neither. Both retain color 0. One unit price is unknown. |
| `reordered` | The same two batches arrive in reverse order. Their original accepted positions remain available. |
| `amended` | Lot 41001 increases from one to two, lot 41002 is removed, and a batch containing four pieces of lot 41003 appears. |
| `review` | The header declares two batches and the response contains only one. Workbench shows the review alongside the last accepted contents. |
| `reversed` | The provider contents return to the original order with a later simulator version. After the amendment this produces a third accepted revision. |

Restart the simulator with the desired `--contents` option between reads. Order detail and order items use the two documented GET routes. Each accepted row retains its original batch and line position. The order currency, each reported line currency, and the exact supplied amounts remain visible. An absent amount displays as unknown. Customer contact and shipping address fields are excluded. Filing remains a separate observation from the order list. [BrickLink order and item methods](https://static.bricklink.com/alpha/default/api_wiki.html)

## How the collector decides what to accept

The fictional service includes an order ID, a monotonically increasing order version, and the expected batch count in both response envelopes. These are simulator extensions. A changed snapshot must have a newer version and complete matching evidence from both reads. A newer confirmation of identical contents advances the version checked for freshness. If a validated header reports a newer version and the items fail to load, that version still fences older results. When the two reads report different versions for the requested order, a complete recheck must reach the higher version. The same rule applies before the first accepted revision. Conflicting evidence at the same version opens a review.

The collector compares the provider inventory IDs and buyer-visible details across batches. Conflicting or absent lot identity, a failed read, mismatched order IDs, or incomplete batch coverage leaves the last accepted contents in place. A later successful recheck can clear the review. Retrying an interrupted request returns its interruption receipt. Use a fresh request ID for a new read.

This checkpoint records order evidence. Customer reservations and allocation against existing holds belong to the [customer demand workflow](https://github.com/abrianbaker80/BrickVault-V2/issues/49). The live provider's available identity and revalidation evidence require separate qualification before a live collector can accept changes. [Order contents checkpoint](https://github.com/abrianbaker80/BrickVault-V2/issues/68) · [Live lot qualification](https://github.com/abrianbaker80/BrickVault-V2/issues/56)
