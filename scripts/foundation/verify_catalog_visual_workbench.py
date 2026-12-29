"""Exercise visual references without a workstation, provider or real catalog data."""

from verify_add_part import bin_with_capacity
from verify_catalog_visuals import COLORS, IMAGE, PIXELS, command
from verify_focused import isolated_instance
from verify_intake_receiving import item, purchase, signed_in, write


def qualify_catalog_visual_workbench(lab, port, browser, run_tests):
    with isolated_instance(lab, "catalog-visual-workbench", port) as instance:
        owner = signed_in(browser, instance)
        item(owner, "part", "EX-71", "Training plate", 0)
        item(owner, "part", "EX-71", "Training plate", 7)
        item(owner, "part", "EX-72", "Training slope", 0)
        item(owner, "part", "EX-73", "Training tile", 15)
        write(owner, "catalog", 0, itemType="part", itemNumber="EX-74", name="Training arch", variant=None,
              colorId=0, colorState="known", condition="used", completeness="complete",
              source="Other fictional catalog", license="permitted", mapping="confirmed")
        for color_id, name, rgb, variant, source in (
            (21, "Sky", "#3399BB", None, "Practice book"),
            (22, "Trans Sky", "#3399BB", None, "Practice book"),
            (23, "Deep sky", "#3090B0", None, "Practice book"),
            (24, "Amber", "#FFAA00", None, "Practice book"),
            (25, "Other mold", "#3399BB", "b", "Practice book"),
            (26, "Other series", "#3399BB", None, "Second practice book"),
        ):
            selected = write(owner, "catalog", 0, itemType="part", itemNumber="EX-75", name="Training panel",
                             variant=variant, colorId=color_id, colorState="known", condition="used",
                             completeness="complete", source=source, license="permitted", mapping="confirmed")
            owner.call(COLORS, "POST", command(selected, name=name, rgb=rgb))
        for source, completeness in (("Book A", "complete"), ("Book B", "complete"), ("Book B", "incomplete")):
            selected = write(owner, "catalog", 0, itemType="part", itemNumber="EX-76", name="Training panel",
                             variant=None, colorId=33, colorState="known", condition="used",
                             completeness=completeness, source=source, license="permitted", mapping="confirmed")
            if source == "Book B" and completeness == "incomplete":
                owner.call(IMAGE, "POST", command(selected, pixels=PIXELS))
        purchase(owner, "Reference practice", 6)
        bin_with_capacity(owner, "REF-01", 10)
        run_tests(instance, "catalog-visuals")
