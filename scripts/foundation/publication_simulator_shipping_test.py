"""Exercise the fictional dispatch provider over actual loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import RemoteDisconnected
import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest import TestCase, main

from publication_simulator import PublicationStore, server_for


@contextmanager
def running(store):
    with server_for(store, 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class ShippingWireTests(TestCase):
    order = "/api/store/v1/orders/72101"

    def setUp(self):
        self.store = PublicationStore()
        self.seed()

    def seed(self, **facts):
        self.store.set_shipping_documents(
            {"meta":{"code":200},"data":{"order_id":72101,"status":"PAID","shipping":{},**facts}},
            {"meta":{"code":200},"data":[]})

    def call(self, origin, path, method="GET", body=None, token=None):
        request = Request(origin+path,method=method,data=body,headers={
            "X-BV-Simulator-Id":self.store.store_id,
            **({"If-Match":'"'+token+'"'} if token else {}),
        })
        try:
            response=urlopen(request,timeout=5)
        except HTTPError as rejected:
            response=rejected
        with response:
            return response.status,json.load(response)

    def read(self, origin):
        status, view=self.call(origin,self.order)
        self.assertEqual(status,200)
        return view["data"],view["meta"]["simulator_order_token"]

    def tracking(self, origin, value, token):
        return self.call(origin,self.order,"PUT",json.dumps({"shipping":{"tracking_no":value}}).encode(),token)

    def shipped(self, origin, token):
        body=b'{"field":"status","value":"SHIPPED"}'
        return self.call(origin,self.order+"/status","PUT",body,token)

    def test_wire_conserves_prefixes_and_rejects_duplicate_notification(self):
        first="PARCEL-A"+"A"*90
        second="PARCEL-B"+"B"*90
        full=f"{first}, {second}"
        with running(self.store) as origin:
            view, token=self.read(origin)
            self.assertIs(view["sent_drive_thru"],False)
            self.assertEqual(self.tracking(origin,first,token)[0],200)
            self.assertEqual(self.shipped(origin,token)[0],412)
            _, token=self.read(origin)
            self.assertEqual(self.tracking(origin,"FOREIGN",token)[0],409)
            self.assertEqual(self.tracking(origin,f"{first}, {first}",token)[0],422)
            self.assertEqual(self.tracking(origin,full,token)[0],200)
            view, token=self.read(origin)
            self.assertEqual(view["shipping"]["tracking_no"],full)
            self.assertEqual(self.call(origin,self.order+"/drive_thru","POST",token=token)[0],422)
            self.assertEqual(self.shipped(origin,token)[0],200)
            _, token=self.read(origin)
            self.assertEqual(self.call(origin,self.order+"/drive_thru","POST",b"null",token)[0],422)
            self.assertEqual(self.call(origin,self.order+"/drive_thru?seller_cc=true","POST",token=token)[0],404)
            status, confirmation=self.call(origin,self.order+"/drive_thru","POST",token=token)
            self.assertEqual((status,confirmation["meta"]["code"]),(200,200))
            self.assertNotIn("data",confirmation)
            view, token=self.read(origin)
            self.assertEqual((view["shipping"]["tracking_no"],view["status"],view["sent_drive_thru"]),
                             (full,"SHIPPED",True))
            self.assertEqual(self.call(origin,self.order+"/drive_thru","POST",token=token)[0],409)
        self.seed(status="SHIPPED")
        with running(self.store) as restarted:
            view,_=self.read(restarted)
            self.assertEqual((view["shipping"]["tracking_no"],view["sent_drive_thru"]),(full,True))

    def test_deferred_status_is_visible_before_reply(self):
        with running(self.store) as origin, ThreadPoolExecutor(max_workers=1) as executor:
            _, token=self.read(origin)
            self.assertEqual(self.tracking(origin,"TRACK-ONE",token)[0],200)
            _, token=self.read(origin)
            applied, release=self.store.defer_status_reply(72101)
            try:
                receipt=executor.submit(self.shipped,origin,token)
                self.assertTrue(applied.wait(3))
                self.assertFalse(receipt.done())
                view,_=self.read(origin)
                self.assertEqual(view["status"],"SHIPPED")
                status, checkpoint=self.call(origin,"/api/store/v1/simulator/checkpoint")
                self.assertEqual((status,checkpoint["data"]["pendingWrites"]),(200,1))
            finally:
                release.set()
            self.assertEqual(receipt.result(timeout=3)[0],200)

    def test_lost_response_retains_effect_through_stale_and_missing_reads(self):
        with running(self.store) as origin:
            _, token=self.read(origin)
            self.assertEqual(self.tracking(origin,"TRACK-ONE",token)[0],200)
            _, token=self.read(origin)
            self.assertEqual(self.shipped(origin,token)[0],200)
            _, token=self.read(origin)
            self.store.inject_shipping(72101,"drive-thru","drop-drive-thru-with-stale-readback")
            with self.assertRaises(RemoteDisconnected):
                self.call(origin,self.order+"/drive_thru","POST",token=token)
            view,stale_token=self.read(origin)
            self.assertIs(view["sent_drive_thru"],False)
            self.assertNotEqual(stale_token,self.store.order_token(72101))
            status,items=self.call(origin,self.order+"/items")
            self.assertEqual((status,items["meta"]["simulator_order_token"]),(200,stale_token))
            self.store.override_shipping_readback(72101,sent_drive_thru=None)
            view,_=self.read(origin)
            self.assertNotIn("sent_drive_thru",view)
            status, checkpoint=self.call(origin,"/api/store/v1/simulator/checkpoint")
            self.assertEqual((status,checkpoint["data"]["pendingWrites"]),(200,1))
            self.store.override_shipping_readback(72101)
            view,_=self.read(origin)
            self.assertIs(view["sent_drive_thru"],True)
            status, checkpoint=self.call(origin,"/api/store/v1/simulator/checkpoint")
            self.assertEqual((status,checkpoint["data"]["pendingWrites"]),(200,0))
        posts=[row for row in self.store.shipping_wire if row["action"]=="drive-thru"]
        self.assertEqual([(post["bodyPresent"],post["httpStatus"]) for post in posts],[(False,None)])


if __name__ == "__main__":
    main()
