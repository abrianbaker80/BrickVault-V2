"""Qualify first-party visual references using fictional catalog rows and RGB pixels."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from verify_focused import isolated_instance
from verify_lot_ownership import signed_in


COLORS = "catalog/visuals/colors"
IMAGE = "catalog/visuals/image"
SOURCE = "Training catalog"
PIXELS = b64encode(bytes(range(256)) * 300).decode("ascii")


def catalog(owner, number, **fields):
    request = dict(commandId=str(uuid4()), expectedRevision=0, itemType="part", itemNumber=number,
                   variant=None, name="Fictional plate", colorId=0, colorState="known", condition="used",
                   completeness="complete", source=SOURCE, license="operator-owned", mapping="confirmed")
    return owner.call("catalog", "POST", {**request, **fields})["entityId"]


def command(item, version=0, **fields):
    return dict(commandId=str(uuid4()), catalogId=item, catalogRevision=1, expectedVersion=version,
                source="Training reference", license="permitted", **fields)


def image_path(item, revision=1):
    return f"{IMAGE}?catalogId={item}&catalogRevision={revision}"


def check_scope(anonymous, owner, part):
    for read, write, body in (
        (COLORS, COLORS, command(part, name="Test", rgb=None)),
        (image_path(part), IMAGE, command(part, pixels=None)),
    ):
        anonymous.call(read, expected=401)
        wrong = {"X-Workspace-Id": str(uuid4())}
        assert owner.call(read, headers=wrong, expected=409)["code"] == "workspace_mismatch"
        assert owner.call(write, "POST", body, headers=wrong, expected=409)["code"] == "workspace_mismatch"
        owner.call(write, "POST", body, headers={"X-CSRF-Token": "invalid"}, expected=403)
        owner.call(write, "POST", body, headers={"Origin": "https://other.invalid"}, expected=403)
        for field in ("source", "license"):
            owner.call(write, "POST", {**body, field: None}, expected=400)
    for fields in (dict(mapping="ambiguous"), dict(license="restricted"), dict(itemType="book"),
                   dict(colorId=None, colorState="unknown")):
        blocked = catalog(owner, str(uuid4()), **fields)
        owner.call(COLORS, "POST", command(blocked, name="Blue", rgb=None), expected=409)
        owner.call(IMAGE, "POST", command(blocked, pixels=PIXELS), expected=409)
        owner.call(image_path(blocked), expected=409)
    unknown = catalog(owner, "NO-COLOR", colorId=None, colorState="not-applicable")
    owner.call(COLORS, "POST", command(unknown, name="Blue", rgb=None), expected=409)
    for item_type in ("minifigure", "set"):
        item = catalog(owner, item_type, itemType=item_type, colorId=None, colorState="not-applicable")
        owner.call(COLORS, "POST", command(item, name="Blue", rgb=None), expected=409)
        saved = owner.call(IMAGE, "POST", command(item, pixels=PIXELS))
        assert saved["pixels"] == PIXELS and owner.call(image_path(item)) == saved


def check_colors(owner, peer, part):
    same = catalog(owner, "0002")
    other = catalog(owner, "0001", source=SOURCE.lower())
    assert owner.call(COLORS) == {"colors": []}
    first = command(part, name="Azure", rgb="#00AAFF")
    for change in (dict(name=None), dict(name=" "), dict(rgb="#00aaff"), dict(license="unknown"),
                   dict(name="\ufeffAzure"), dict(source="Training reference\ufeff"),
                   dict(name="A" * 81), dict(source=""), dict(source="A" * 81), dict(colorId=2)):
        owner.call(COLORS, "POST", {**first, **change}, expected=400)
    owner.call(COLORS, "POST", {**first, "name": "A" * (17 * 1024)}, expected=413)
    saved = owner.call(COLORS, "POST", first)
    assert saved == dict(catalogSource=SOURCE, colorId=0, version=1, name="Azure", rgb="#00AAFF",
                         source=first["source"], license=first["license"], commandId=first["commandId"])
    assert peer.call(COLORS) == {"colors": [saved]}
    assert peer.call(COLORS, "POST", {**first, "name": "Blue"}, expected=409)["code"] == "command_mismatch"
    conflicting = {**command(part, pixels=None), "commandId": first["commandId"]}
    assert peer.call(IMAGE, "POST", conflicting, expected=409)["code"] == "command_mismatch"
    # Distinct catalog identities with the same source/color share one version sequence.
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda args: args[0].call(COLORS, "POST",
            command(args[1], 1, name=args[2], rgb=None), expected=(200, 409)),
            ((owner, part, "Sky"), (peer, same, "Lake"))))
    assert sum(row.get("version") == 2 for row in results) == 1
    assert sum(row.get("code") == "catalog_visual_stale" for row in results) == 1
    alternate = owner.call(COLORS, "POST", command(other, name="Another blue", rgb=None))
    assert alternate["version"] == 1 and alternate["catalogSource"] == SOURCE.lower()
    cleared = peer.call(COLORS, "POST", command(same, 2, name=None, rgb=None))
    assert cleared["version"] == 3 and cleared["rgb"] is cleared["name"] is None
    assert owner.call(COLORS, "POST", first) == saved
    assert {row["catalogSource"]: row for row in owner.call(COLORS)["colors"]} == {SOURCE: cleared, SOURCE.lower(): alternate}
    catalog(owner, "0001", id=other, expectedRevision=1, source=SOURCE.lower(), license="restricted")
    assert owner.call(COLORS) == {"colors": [cleared]}
    # A copied BOM is valid in an existing catalog identity. Keep this key distinct.
    original = "\ufeff" + SOURCE + "\ufeff"
    copied = catalog(owner, "0001", source=original)
    added = owner.call(COLORS, "POST", command(copied, name="Fictional blue", rgb=None))
    assert added["version"] == 1 and added["catalogSource"] == original
    assert {row["catalogSource"]: row for row in peer.call(COLORS)["colors"]} == {SOURCE: cleared, original: added}


def check_images(owner, peer, part):
    path = image_path(part)
    empty = dict(catalogId=part, catalogRevision=1, version=0, commandId=None, pixels=None, source=None, license=None)
    assert owner.call(path) == empty
    owner.call(path + "&catalogRevision=2", expected=400)
    owner.call(image_path(part, 2), expected=409)
    first = command(part, pixels=PIXELS)
    for change in (dict(pixels=""), dict(pixels=PIXELS[:-1] + "="), dict(pixels=None, url="https://example.invalid"),
                   dict(license="restricted"), dict(expectedVersion=-1)):
        owner.call(IMAGE, "POST", {**first, **change}, expected=400)
    owner.call(IMAGE, "POST", {**first, "pixels": "A" * (160 * 1024)}, expected=413)
    with ThreadPoolExecutor(2) as pool:
        saved, replay = pool.map(lambda client: client.call(IMAGE, "POST", first), (owner, peer))
    assert saved == replay == peer.call(path)
    assert saved == dict(catalogId=part, catalogRevision=1, version=1, pixels=PIXELS, source=first["source"],
                         license=first["license"], commandId=first["commandId"])
    assert owner.call(IMAGE, "POST", {**first, "pixels": None}, expected=409)["code"] == "command_mismatch"
    assert owner.call(IMAGE, "POST", command(part, pixels=None), expected=409)["code"] == "catalog_visual_stale"
    cleared = peer.call(IMAGE, "POST", command(part, 1, pixels=None))
    assert cleared == owner.call(path) and cleared["version"] == 2 and cleared["pixels"] is None
    assert cleared["commandId"] and cleared["source"] and cleared["license"]
    catalog(owner, "0001", id=part, expectedRevision=1, name="Revised fictional plate")
    assert owner.call(path, expected=409)["code"] == "catalog_visual_identity_changed"
    owner.call(IMAGE, "POST", command(part, 2, pixels=PIXELS), expected=409)
    owner.call(COLORS, "POST", command(part, 3, name="Blue", rgb=None), expected=409)
    assert owner.call(IMAGE, "POST", first) == saved
    assert owner.call(image_path(part, 2)) == {**empty, "catalogRevision": 2}


def qualify_catalog_visuals(lab, port, browser):
    with isolated_instance(lab, "catalog-visuals", port) as instance:
        owner, peer = signed_in(browser, instance), signed_in(browser, instance)
        part = catalog(owner, "0001")
        check_scope(browser(instance), owner, part)
        check_colors(owner, peer, part)
        check_images(owner, peer, part)
        assert all(row["kind"] == "catalog" for row in owner.call("workspace?audit=all")["audit"])
        assert instance.sql("""
            SELECT count(*)=9 AND count(a.command_id)=9 AND count(j.command_id)=0
                AND (SELECT count(*) FROM brickvault.catalog_visual_colors)=5
                AND (SELECT count(*) FROM brickvault.catalog_visual_images)=4
                AND NOT EXISTS (SELECT FROM brickvault.deliveries)
                AND NOT EXISTS (SELECT FROM brickvault.placements)
                AND NOT EXISTS (SELECT FROM brickvault.offers)
                AND NOT EXISTS (SELECT FROM brickvault.sim_publication_intents)
                AND NOT EXISTS (SELECT FROM brickvault.sim_marketplace_calls)
            FROM brickvault.commands c LEFT JOIN brickvault.audit a USING (command_id)
            LEFT JOIN brickvault.jobs j USING (command_id)
            WHERE c.kind IN ('catalog-visual-color','catalog-visual-image')
            """, role="bv_api") == "t"
        print("Catalog visual rights, exact source and revision, concurrent saves, clears and replay passed.", flush=True)
