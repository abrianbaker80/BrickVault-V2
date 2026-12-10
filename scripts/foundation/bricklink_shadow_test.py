"""Off-store contract and evidence checks for the read-only qualification command."""

import base64
import hashlib
import hmac
import json
from urllib.parse import quote, unquote
from datetime import timedelta
from decimal import Decimal
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

import bricklink_shadow as shadow


class ShadowTests(TestCase):
    def setUp(self):
        self.expires = shadow.now() + timedelta(minutes=5)
        self.row = {"inventory_id": 17, "quantity": 2, "unit_price": "2.3400", "description": "Box included"}
        self.order = {"order_id": 21, "status": "PAID", "buyer_name": "Private buyer"}
        self.scopes = {name: [] for name in (*shadow.INVENTORY, *shadow.ORDERS)}
        self.scopes.update(available=[self.row], unfiled=[self.order])
        self.snapshot = {"format": 1, "observedAt": shadow.now().isoformat(), "scopes": self.scopes,
                         "allowance": {"calls": 8, "startsAt": shadow.now().isoformat(), "expiresAt": self.expires.isoformat()}}

    def test_all_scopes_difference_and_redaction(self):
        calls, evidence = [], []
        def fetch(path, params):
            calls.append((path, params))
            data = []
            if params.get("status") == "Y":
                data = [self.row | {"quantity": 1, "unit_price": Decimal("2.34")}]
            if params.get("filed") == "true":
                data = [self.order]
            return {"meta": {"code": 200}, "data": data}
        self.scopes["reserved"] = None
        self.assertTrue(shadow.observe(fetch, shadow.reference(self.snapshot), evidence.append, self.expires))
        self.assertEqual(calls, [("inventories", {"status": s}) for s in ("Y", "S", "B", "C", "N", "R")] +
                         [("orders", {"direction": "in", "filed": f}) for f in ("false", "true")])
        self.assertEqual(evidence[1]["changed"], [{"id": 17, "fields": ["quantity"]}])
        self.assertEqual(evidence[11]["state"], "reference-coverage-unknown")
        self.assertEqual(evidence[13]["onlyInV1"], [21])
        self.assertEqual(evidence[15]["onlyOnBrickLink"], [21])
        self.assertNotIn("Private buyer", json.dumps(evidence))
        self.assertNotIn("Box included", json.dumps(evidence))

    def test_compare_v1_without_scope_membership(self):
        def sweep(duplicate):
            evidence = []
            def fetch(path, params):
                present = params.get("status") in (("B", "S") if duplicate else ("B",))
                return {"meta": {"code": 200}, "data": [self.row] if present else []}
            self.assertTrue(shadow.observe(fetch, dict.fromkeys(self.scopes), evidence.append, self.expires,
                                          shadow.rows("available", [self.row])))
            return evidence[-2]
        self.assertEqual(sweep(False)["state"], "matched")
        self.assertEqual(sweep(True)["overlappingIds"], [17])

    def test_partial_invalid_response_never_means_empty(self):
        for envelope in ({"meta": {"code": 429}, "data": []}, {"meta": {"code": 200}, "data": [self.row, self.row]},
                         {"meta": {"code": 200}, "data": None}):
            evidence = []
            self.assertFalse(shadow.observe(lambda *_: envelope, shadow.reference(self.snapshot), evidence.append, self.expires))
            self.assertEqual([r["state"] for r in evidence], ["attempted", "incomplete"])

    def test_fixed_oauth1_signature_matches_independent_signer(self):
        keys = dict(consumerKey="training/key", consumerSecret="sample & key", token="training+token", tokenSecret="fictional/secret")
        header = shadow.authorization("orders", {"direction": "in", "filed": "true"}, keys, "fictional-42", 1234567890)
        # Fixed encoded fixture inputs provide an independent canonicalization oracle.
        parameters = ("direction=in&filed=true&oauth_consumer_key=training%2Fkey&oauth_nonce=fictional-42&"
                      "oauth_signature_method=HMAC-SHA1&oauth_timestamp=1234567890&oauth_token=training%2Btoken&oauth_version=1.0")
        base = "GET&https%3A%2F%2Fapi.bricklink.com%2Fapi%2Fstore%2Fv1%2Forders&" + quote(parameters, safe="")
        expected = base64.b64encode(hmac.digest(b"sample%20%26%20key&fictional%2Fsecret", base.encode(), hashlib.sha1)).decode()
        fields = dict(part.split("=", 1) for part in header.removeprefix("OAuth ").split(", "))
        self.assertEqual(unquote(fields["oauth_signature"].strip('"')), expected)

    def test_unknown_price_and_missing_description_remain_unknown(self):
        expected = shadow.rows("available", [self.row])
        seen = shadow.rows("available", [{"inventory_id": 17, "quantity": 2}])
        self.assertEqual(shadow.compare(expected, seen)["unknownFields"], [{"id": 17, "fields": ["unit_price", "description"]}])

    def test_expired_allowance_sends_nothing(self):
        evidence = []
        self.assertFalse(shadow.observe(lambda *_: self.fail("unexpected GET"), shadow.reference(self.snapshot),
                                         evidence.append, shadow.now() - timedelta(minutes=1)))
        self.assertEqual(evidence, [{"scope": "available", "state": "allowance-expired"}])

    def test_cli_reserves_authorized_source_before_network_and_rejects_reuse(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ref, key = root / "reference", root / "key"
            keys = dict.fromkeys(shadow.KEY_NAMES, "fictional")
            ref.write_text(json.dumps(self.snapshot | {"clientFingerprint": shadow.client_fingerprint(keys)}))
            key.write_text(json.dumps(keys))
            def run(report):
                with patch("sys.argv", ["shadow", "--report", str(root / report), "--reference", str(ref), "--credentials", str(key)]):
                    shadow.main()
            def failed(*_):
                self.assertTrue((root / "reference.used").is_file())
                raise TimeoutError()
            with patch.object(shadow, "live_reader", return_value=failed):
                with self.assertRaises(SystemExit):
                    run("first")
                with self.assertRaises(FileExistsError):
                    run("second")
            self.assertEqual(json.loads((root / "first").read_text().splitlines()[-1])["state"], "incomplete")


if __name__ == "__main__":
    main()
