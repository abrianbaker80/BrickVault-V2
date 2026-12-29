"""Fictional print inputs only. Never read worksheet files or open a browser."""

from copy import deepcopy
from html.parser import HTMLParser
from unittest import TestCase
from uuid import UUID

from count_sheet import count_sheet


RELEASE = "a1" * 20
PLAN = "bc" * 32


def uid(number):
    return str(UUID(int=number))


def template(key, bin_key=1):
    item = dict(item_type="PART", item_no="3001", condition="U", color=uid(550), color_state="local",
                color_name="Example blue", set_subcondition=None, has_box=None, has_instructions=None,
                bl_inventory_id=str(400 + key), inventory_key=str(key))
    return dict(release=RELEASE, plan_sha256=PLAN, lot=uid(100000 + key), location_id=uid(200000 + bin_key),
                bin_code=f"A-{bin_key:02d}", position_id=uid(300000 + bin_key * 10000 + key),
                identity=item, counted_units=None, evidence_id=None, witness_id=None, observed_at=None)


def render(rows):
    return count_sheet(rows, release=RELEASE, plan_sha256=PLAN)


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class CountSheetTests(TestCase):
    def test_groups_bins_without_mutation_or_losing_split_lot_references(self):
        rows = [template(7, 2), template(7), template(8)]
        before = deepcopy(rows)
        html = render(rows)
        self.assertEqual(rows, before)
        self.assertEqual(render(rows[::-1]), html)
        self.assertEqual(html.count("<tbody "), 2)
        self.assertEqual(html.count("Lot 7<"), 2)
        self.assertLess(html.index("A-01"), html.index("A-02"))
        self.assertIn("Part 3001", html)
        self.assertIn("Used · Example blue", html)
        self.assertIn("Listing 407", html)
        self.assertIn(RELEASE, html)
        self.assertIn(PLAN, html)
        for r in rows:
            self.assertEqual(html.count(r["position_id"]), 1)
            for key in ("lot", "location_id"):
                self.assertNotIn(r[key], html)
        self.assertNotIn(rows[0]["identity"]["color"], html)

    def test_identifies_sets_and_preserves_unknown_values(self):
        plain, boxed, unknown = [template(i) for i in (1, 2, 3)]
        for row, flags in ((plain, False), (boxed, True)):
            row["identity"].update(item_type="SET", item_no="Example-1", condition="N", color=None,
                                   color_name=None, color_state="inapplicable", set_subcondition="C",
                                   has_box=flags, has_instructions=flags, bl_inventory_id=None)
        unknown["identity"].update(condition="I", color=None, color_name=None, color_state="unknown")
        html = render([plain, boxed, unknown])
        self.assertIn("Set Example-1", html)
        self.assertIn("Recorded · New · Complete", html)
        self.assertIn("Inspect each set.", html)
        self.assertIn("record each group and its count separately", html)
        for name in ("Condition", "Completeness", "Box present?", "Instructions?"):
            self.assertEqual(html.count(f"<span>{name}</span>"), 2)
        self.assertNotIn("Inspect each set.", render([unknown]))
        self.assertIn("New · Complete · With box · With instructions", html)
        self.assertIn("New · Complete · No box · No instructions", html)
        self.assertIn("Review condition I · Color unknown", html)
        self.assertNotIn("Listing None", html)
        self.assertNotIn("Color unknown", render([boxed]))

    def test_print_and_screen_structure_has_blank_writing_spaces(self):
        html = render([template(1), template(2)])
        self.assertEqual(html.count('scope="row"'), 2)
        self.assertEqual(html.count('scope="col"'), 5)
        self.assertEqual(html.count('<span class="line"></span>'), 6)
        self.assertIn("<caption", html)
        self.assertIn("<thead", html)
        for text in ("Count", "Date, time, UTC offset", "14:35 −06:00", "Initials", "Cutover on hold", "Write 0", "Leave unchecked rows blank",
                     "no stock changes", "table-header-group", "break-inside:avoid", "@media print",
                     "@media screen", "default-src 'none'"):
            self.assertIn(text, html)
        self.assertNotIn("quantity", html.lower())
        empty = render([])
        self.assertNotIn("<table", empty)
        self.assertIn("No positions are available to count.", empty)
        self.assertIn("Cutover on hold", empty)

    def test_external_text_is_inert_in_both_attributes_and_cells(self):
        row = template(1)
        row["bin_code"] = 'X" & <img>'
        row["identity"].update(item_no="</td><script>bad()</script>", color_name="Brown & 'tan'")
        html = render([row])
        self.assertIn("Brown &amp; &#x27;tan&#x27;", html)
        self.assertIn("X&quot; &amp; &lt;img&gt;", html)
        self.assertIn("&lt;script&gt;", html)
        for tag, attrs in Tags(html).tags:
            self.assertNotIn(tag, ("script", "img", "link", "a", "form", "input", "iframe", "object"))
            self.assertFalse({"src", "href", "onclick", "onerror"}.intersection(attrs))

    def test_must_be_blank_for_this_plan_and_release(self):
        row = template(1)
        for field, value in (("counted_units", 0), ("observed_at", "2026-01-03T10:00:00Z"),
                             ("evidence_id", uid(85)), ("witness_id", uid(54)), ("quantity", 12),
                             ("plan_sha256", "cb" * 32), ("release", "aa" * 20), ("position_id", None)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                render([dict(row, **{field: value})])
        for release, plan in ((RELEASE[:7], PLAN), ("z" * 40, PLAN), (RELEASE, PLAN[:-1]), (RELEASE, None)):
            with self.assertRaises(ValueError):
                count_sheet([], release=release, plan_sha256=plan)

    def test_duplicate_rows_and_ambiguous_locations_or_lots_fail(self):
        row = template(1)
        for other in (row, dict(row, position_id=uid(1)), dict(template(2), position_id=row["position_id"]),
                      dict(template(2), bin_code="A-04"), dict(template(2, 3), bin_code="a-01"),
                      dict(template(2, 3), lot=row["lot"]), dict(template(1, 3), lot=uid(4))):
            with self.assertRaises(ValueError):
                render([row, other])

    def test_rejects_invalid_or_additional_identity_data(self):
        row = template(1)
        for edit in (dict(color_name=None, color_state="missing"), dict(item_no=None),
                     dict(customer="private"), dict(inventory_key="<img>"), dict(bl_inventory_id=""),
                     dict(has_box=True), dict(color=1), dict(condition="raw")):
            with self.subTest(fields=list(edit)), self.assertRaises(ValueError):
                render([dict(row, identity=dict(row["identity"], **edit))])
        for invalid in (None, (), [None], [{}], [dict(row, identity=None)]):
            with self.assertRaises(ValueError):
                render(invalid)

    def test_large_worksheet_has_one_shared_header_and_unambiguous_references(self):
        rows = [template(n, n % 100 + 1) for n in range(1, 2001)]
        html = render(rows)
        self.assertEqual(html.count("<thead"), 1)
        self.assertEqual(html.count("<tbody "), 100)
        self.assertEqual(html.count('scope="row"'), 2000)
        self.assertEqual(html.count('class="ref"'), 2000)
        self.assertEqual(html.count("<style>"), 1)
