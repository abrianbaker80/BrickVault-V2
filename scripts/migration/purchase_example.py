"""Fictional purchase history alongside the existing customer orders."""

from examples import example, uid
from snapshot import FIELDS, digest


def purchase_example(*, interrupted=False):
    bundle = example(interrupted=interrupted)
    label = "interrupted purchase example" if interrupted else "purchase example"
    bundle.update(snapshot=uid(106 if interrupted else 105), database_sha256=digest(label + " database"),
                  archive_sha256=digest(label + " archive"))
    when = "2025-12-29T10:00:00"
    additions = {
        "orders": [
            (18, 504, "out", "received", when, None, None, "11.33", "2.50", False),
            (19, 505, "out", "cancelled", when, None, None, "1.50", "0.00", False),
        ],
        "order_items": [
            (64, 18, 11, 601, 999, "PART", "Fiction-1", 2, "U", 3, "1.2345", 0, 0, 0),
            (65, 18, None, None, 1021, "SET", "Sample-2", None, "U", 1, "5.1250", 0, 0, 0),
            (66, 19, None, 602, 1022, "PART", "Fiction-1", 2, "U", 2, "0.7500", 0, 0, 0),
        ],
    }
    for stream, additions_for_stream in additions.items():
        source = bundle["sources"][stream]
        rows = source["rows"]
        rows.extend(dict(zip(FIELDS[stream], values, strict=True)) for values in additions_for_stream)
        source.update(count=len(rows), checksum=digest(rows))

    # The received order has a 0.0015 residual at the original line precision.
    # Neither purchase changes the local stock or the customer's reservation.
    controls = bundle["controls"]
    controls["custody"]["ordered"] += 6
    controls["money"]["line_price"].update({"64": "1.2345", "65": "5.1250", "66": "0.7500"})
    controls["money"]["total_and_shipping"].update({"18": ["11.33", "2.50"], "19": ["1.50", "0.00"]})
    return bundle
