"""Exercise receipt-specific condition details on fictional stock."""

from verify_add_part import ADD_PART, base_request, bin_with_capacity, save
from verify_focused import isolated_instance
from verify_intake_receiving import item, purchase, signed_in, write
from verify_intake_stations import unique_id
from verify_pooled_offers import CAPABILITIES, CURRENT
from verify_publication import PAGE, PublicationStore, operator, poll, simulator, submit, writes
from verify_receiving import INVOICE_READ_HEADERS


def notes(buyer="", private="", grade=None):
    return dict(grade=grade, buyerNote=buyer, privateNote=private)


def seed_workspace(owner):
    a = bin_with_capacity(owner, "NOTE-A", None)
    b = bin_with_capacity(owner, "NOTE-B", None)
    part = write(owner, "catalog", 0, itemType="part", itemNumber="NOTE-1", variant=None, name="Training brick",
                 colorId=7, colorState="known", condition="used", completeness="not-applicable",
                 source="Fictional intake catalog", license="operator-owned", mapping="confirmed")
    item(owner, "minifigure", "NF-1", "Training figure")
    write(owner, "catalog", 0, itemType="minifigure", itemNumber="NF-1", variant=None, name="Training figure",
          colorId=None, colorState="not-applicable", condition="new", completeness="complete",
          source="Fictional intake catalog", license="operator-owned", mapping="confirmed")
    purchase(owner, "Figure intake", 10)
    purchase(owner, "Later intake", 4)
    first = purchase(owner, "Note sources", 9)
    second = purchase(owner, "Similar sources", 3)
    third = purchase(owner, "Other sources", 3)
    for source, revision, buyer, local in (
        (first, 1, "Light scratches", "Shelf check"), (first, 3, "Good print", "Local note"),
        (second, 1, "Light scratches", "Previously sorted"), (third, 1, "Good print", "Separate tray")
    ):
        save(owner, {**base_request(part, source, a if revision == 1 else b, "NOTE-A" if revision == 1 else "NOTE-B"),
                     "reference": buyer, "expectedRevision": revision, "stockNotes": notes(buyer, local)})
    distinct = item(owner, "part", "NOTE-2", "Different brick", 7)
    save(owner, {**base_request(distinct, first, a, "NOTE-A"), "reference": "Other item", "expectedRevision": 5})
    train = item(owner, "set", "NS-1", "Training train")
    for included, price in ((True, 4800), (False, 3200)):
        contents = dict(includesBox=included, includesInstructions=included)
        source = purchase(owner, "Boxed train" if included else "Loose train", 3)
        save(owner, {**base_request(train, source, b, "NOTE-B"), "setContents": contents,
                     "draftPrice": dict(unitPriceMinor=price, currency="USD")})


def check_notes(instance, owner, store, simulator_port):
    a = bin_with_capacity(owner, "SOURCE", None)
    b = bin_with_capacity(owner, "DEST", None)
    figure = write(owner, "catalog", 0, itemType="minifigure", itemNumber="FIG-A", variant=None,
                   name="Training figure", colorId=0, colorState="known", condition="used",
                   completeness="not-applicable", source="Fictional catalog", license="operator-owned", mapping="confirmed")
    first = purchase(owner, "Figure samples", 9)
    other = purchase(owner, "Separate purchase", 3)
    entry = base_request(figure, first, a, "SOURCE")
    for invalid, status in ((notes(), 400), (notes("x" * 513), 400), (notes(private="Tray\t5"), 400),
                            (notes(grade="Excellent"), 400), (notes(grade="New: Assembled"), 409),
                            (notes("Used: Fair - Cracked Torso", grade="Used: Excellent"), 409)):
        save(owner, {**entry, "stockNotes": invalid}, expected=status)
    part = item(owner, "part", "PART-A", "Training part", 1)
    assert save(owner, {**entry, "catalogId": part, "stockNotes": notes(grade="Used: Poor")},
                expected=409)["code"] == "stock_notes_invalid"
    private = "Training tray 17"
    details = notes("Scratches", private, "Used: Good")
    entry.update(stockNotes=details, draftPrice={"unitPriceMinor": 275, "currency": "USD"})
    receipt = save(owner, entry)
    assert save(owner, entry) == receipt == owner.call(f"{ADD_PART}/{entry['commandId']}")
    for replacement in (notes("Scratches", private, "Used: Fair"), notes("Scratches", "Tray", "Used: Good"),
                        notes("Faded Print", private, "Used: Good")):
        assert save(owner, {**entry, "stockNotes": replacement}, expected=409)["code"] == "command_mismatch"
    second = save(owner, {**base_request(figure, first, a, "SOURCE"), "expectedRevision": 4,
                          "stockNotes": notes("Scratches", private, "Used: Fair")})
    plain = save(owner, {**base_request(figure, first, a, "SOURCE"), "expectedRevision": 6,
                         "stockNotes": notes(private=private)})
    foreign = save(owner, {**base_request(figure, other, a, "SOURCE"), "stockNotes": details})
    def backing(saved):
        return dict(placementId=saved["placementId"], quantity=1)
    draft = dict(commandId=unique_id(), purchaseId=first, catalogId=figure, expectedRevision=8, currency="USD",
                 unitPriceMinor=230, backing=[backing(second), backing(plain)])
    assert owner.call("receiving/offers", "POST", draft, expected=409)["code"] == "stock_description_mismatch"
    pool = dict(draft, commandId=unique_id(), expectedCatalogRevision=1, backing=[backing(second)],
                additionalSources=[dict(purchaseId=other, expectedRevision=3, backing=[backing(foreign)])])
    assert owner.call("receiving/pooled-offers", "POST", pool, headers=CAPABILITIES,
                      expected=409)["code"] == "stock_description_mismatch"
    move = dict(commandId=unique_id(), purchaseId=first, expectedRevision=8, sourcePlacementId=second["placementId"],
                sourceLocationId=a, destinationLocationId=b, confirmedSourceLocationCode="SOURCE",
                confirmedDestinationLocationCode="DEST", quantity=2, reason="Reorganize training stock", backing=[])
    moved = owner.call("receiving/transfers", "POST", move)
    layer, = owner.call(f"receiving/bins/{b}")["layers"]
    assert layer["deliveryId"] == second["deliveryId"] and layer["placementId"] == moved["entityId"]
    assert layer["stockNotes"] == notes("Scratches", private, "Used: Fair")
    transferred = dict(draft, commandId=unique_id(), expectedRevision=9,
                       backing=[backing(second), dict(placementId=moved["entityId"], quantity=1)])
    saved = owner.call("receiving/offers", "POST", transferred)
    workspace = owner.call(CURRENT, headers={**CAPABILITIES, **INVOICE_READ_HEADERS})
    row = next(p for p in workspace["purchases"] if p["id"] == first)
    assert row["revision"] == 10 and len(row["deliveries"]) == 3
    offer = receipt["offerId"]
    description = "Used: Good - Scratches"
    assert {o["id"]: o["buyerDescription"] for o in row["offers"]} == {
        offer: description, saved["entityId"]: "Used: Fair - Scratches"}
    assert private not in str(row["offers"])
    evidence = f"SELECT count(*) FROM brickvault.read_offer_with_description(ARRAY['{offer}'::uuid])"
    assert instance.sql(evidence, role="bv_worker") == "0"
    preview = owner.call(f"{PAGE}/preview?offerId={offer}")
    assert preview["offer"]["buyerDescription"] == description and private not in str(preview)
    change = dict(commandId=unique_id(), offerId=offer, token=preview["token"], operation="create",
                  reason="Fictional draft comparison", targetQuantity=1, terms={"description": "Different grade"})
    assert owner.call(PAGE + "/intents", "POST", change, expected=409)["code"] == "publication_precondition"
    assert not writes(store)
    operator(instance, "configure-publication", "--simulator-port", str(simulator_port))
    intent, _ = submit(owner, offer, "create", targetQuantity=1, terms={"description": description})
    result = poll(owner, intent, {"confirmed", "blocked", "uncertain", "rejected"})
    assert result["state"] == "confirmed", result["reason"]
    assert result["observed"]["terms"]["description"] == description
    request, = writes(store)
    assert request[0] == "POST" and private not in str(request) and private not in str(result)
    preview = owner.call(f"{PAGE}/preview?offerId={offer}")
    edit = dict(change, commandId=unique_id(), token=preview["token"], operation="terms")
    del edit["targetQuantity"]
    assert owner.call(PAGE + "/intents", "POST", edit, expected=409)["code"] == "publication_precondition"
    assert len(writes(store)) == 1
    print("Grade and description checks, receipt replay, transfer, pooling and simulator listing readback passed.", flush=True)


def qualify_stock_notes(lab, port, browser, run_tests):
    store = PublicationStore()
    with simulator(store) as local_port, isolated_instance(lab, "stock-notes-api", port) as instance:
        check_notes(instance, signed_in(browser, instance), store, local_port)
    with isolated_instance(lab, "stock-notes-ui", port) as instance:
        seed_workspace(signed_in(browser, instance))
        run_tests(instance, "stock-notes")
