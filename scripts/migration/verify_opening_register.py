"""Check both inventory origins against independently read custody and receipt records."""

from urllib.parse import urlencode

from values import require
from verify_intake_stations import unique_id
from verify_location_registry import LABEL, detail
from verify_receiving import post


REGISTER = "inventory/positions?opening=true"


def verify_pages(owner, positions, receipt=None, *, admitted=True, limit=25, **filters):
    """A single keyset covers both arrays. Totals include matches outside the page."""
    opening = {p["positionId"]: p for p in positions}
    units = sum(p["binQuantity"] for p in positions)
    placed = receipt["placementId"] if receipt else None
    ids = sorted([*opening, *([placed] if receipt else [])])
    require(len(opening) == len(positions) and len(set(ids)) == len(ids))
    url = REGISTER + "&" + urlencode(dict(limit=limit, **filters))
    for start in range(0, max(1, len(ids)), limit):
        cursor = "&after=" + ids[start-1] if start else ""
        result = owner.call(url + cursor)
        require(result["complete"] and result["scope"] == "inventory-positions" and result["asOf"])
        require(result["matchingPositions"] == len(ids) and result["matchingUnits"] == units + (2 if receipt else 0))
        page = ids[start:start+limit]
        require(result.get("nextAfter") == (page[-1] if start+limit < len(ids) else None))
        require(("opening" in result) == admitted)
        if admitted:
            block = result["opening"]
            require(block["matchingPositions"] == len(opening) and block["matchingUnits"] == units)
            require(block["rows"] == [opening[key] for key in page if key in opening])
        if placed in page:
            saved, = result["rows"]
            layer = saved["layer"]
            require(layer["placementId"] == placed and layer["purchaseId"] == receipt["purchaseId"])
            require(layer["quantity"] == 2)
        else:
            require(not result["rows"])


def verify_register(owner, positions, receipt, a, b, spare, part, other):
    require(owner.call("inventory/positions?opening=false", expected=409)["code"] == "opening_stock_in_scope")
    require(owner.call(REGISTER, headers={"X-Workspace-Id": unique_id()}, expected=409)["code"] == "workspace_mismatch")
    for invalid in ("limit=0", "limit=101", "itemType=unknown"):
        require(owner.call(REGISTER + "&" + invalid, expected=400)["code"] == "invalid_stock_search")
    for size in (1, 2, 3, 25):
        verify_pages(owner, positions, receipt, limit=size)
    for term in ("fICTion-1", " Training plate ", part, "PART"):
        verify_pages(owner, positions, receipt, itemType="part", q=term)
    for term in ("999", "1014"):
        verify_pages(owner, [p for p in positions if p["inventoryId"] == term], q=term)
    for p in positions:
        verify_pages(owner, [p], positionId=p["positionId"])
        verify_pages(owner, [p], q=p["positionId"])
    verify_pages(owner, [], receipt, admitted=False, positionId=receipt["placementId"])
    verify_pages(owner, [], receipt, q="Independent test receipt")
    verify_pages(owner, [], q=other)
    verify_pages(owner, [], admitted=False, locationId=spare)
    verify_pages(owner, [], admitted=False, itemType="set")
    verify_pages(owner, [p for p in positions if p["locationId"] == a], receipt, locationId=a, limit=2)
    second = [p for p in positions if p["locationId"] == b]
    verify_pages(owner, second, q="a-02")
    post(owner, LABEL, detail(owner, b)["bin"]["location"]["revision"], locationId=b, label="Shelf.Back")
    verify_pages(owner, second, q="shelf.back")
    verify_pages(owner, [], q="Shelf.Bac")
    verify_pages(owner, [], q="Shelf.Back", locationId=a)
    # A text filter can hide all opening matches. It cannot make the full
    # part scope eligible for a receipt-only matching recount.
    request = dict(previewId=unique_id(), scope="matching", positionIds=[], q="Independent test receipt",
                   itemType="part", locationId=None)
    path = "inventory/recounts/previews"
    require(owner.call(path, "POST", request, expected=409)["code"] == "opening_stock_in_scope")
    selected = dict(request, previewId=unique_id(), scope="selected", positionIds=[receipt["placementId"]],
                    itemType=None, q=None)
    frozen = owner.call(path, "POST", selected)
    require(frozen["complete"] and frozen["total"] == 1 and frozen["mode"] == "selected")
    require(frozen["rows"][0]["positionId"] == receipt["placementId"])
