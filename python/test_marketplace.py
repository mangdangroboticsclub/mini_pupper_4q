import io
import json
import unittest
import urllib.error

from marketplace import MarketplaceProxy
from test_identity import test_identity


class Manager:
    cloud_url = "http://gateway.test"

    def __init__(self, available=True):
        self._identity = test_identity() if available else None

    def ensure(self):
        return self._identity


class Reply:
    def __init__(self, body=b"{}", status=200, content_type="application/json"):
        self.body = body
        self.status = status
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, size=-1):
        return io.BytesIO(self.body).read(size)


class MarketplaceTest(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def open_reply(request, timeout):
            self.calls.append((request, timeout))
            return Reply(b'{"skills":[]}')

        self.proxy = MarketplaceProxy(Manager(), opener=open_reply)

    def test_public_route_mapping_and_query(self):
        for rest, expected in (
            ("skills", "/v1/skills"),
            ("skills/tags", "/v1/skills/tags"),
            ("skills/a~b/manifest", "/v1/skills/a~b/manifest"),
            ("storefront", "/v1/storefront"),
            ("orders/order-1", "/v1/orders/order-1"),
        ):
            with self.subTest(rest=rest):
                status, _, body = self.proxy.request("GET", rest, "currency=USD")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {"skills": []})
                self.assertEqual(self.calls[-1][0].full_url, "http://gateway.test" + expected + "?currency=USD")

    def test_robot_routes_inject_provisioned_id(self):
        status, _, _ = self.proxy.request("POST", "robot/skills", body=b'{"skill_id":"a~b"}')
        self.assertEqual(status, 200)
        request = self.calls[-1][0]
        self.assertEqual(request.full_url, "http://gateway.test/v1/robots/MPX-AJZ7J8Y0YTDS/skills")
        self.assertEqual(request.data, b'{"skill_id":"a~b"}')
        self.assertEqual(request.get_method(), "POST")

    def test_artifact_adds_robot_id_and_preserves_binary_type(self):
        def artifact_reply(request, timeout):
            self.calls.append((request, timeout))
            return Reply(b"\x00policy\xff", content_type="application/octet-stream")

        self.proxy.opener = artifact_reply
        status, content_type, body = self.proxy.request(
            "GET", "skills/a~b/versions/1/artifact", "download=1",
        )
        self.assertEqual((status, content_type, body), (200, "application/octet-stream", b"\x00policy\xff"))
        self.assertEqual(
            self.calls[-1][0].full_url,
            "http://gateway.test/v1/skills/a~b/versions/1/artifact?download=1&robot_uuid=MPX-AJZ7J8Y0YTDS",
        )

    def test_unknown_paths_and_missing_identity_fail_locally(self):
        for rest in ("", "unknown", "skills/../orders", "skills\\orders"):
            with self.subTest(rest=rest):
                status, _, _ = self.proxy.request("GET", rest)
                self.assertEqual(status, 404)
        unavailable = MarketplaceProxy(Manager(available=False), opener=self.proxy.opener)
        status, _, _ = unavailable.request("GET", "robot/skills")
        self.assertEqual(status, 404)
        self.assertEqual(self.calls, [])

    def test_get_cache_orders_and_artifact_exclusions(self):
        clock = [0.0]
        self.proxy.clock = lambda: clock[0]
        self.proxy.request("GET", "skills", "currency=USD")
        self.proxy.request("GET", "skills", "currency=USD")
        self.assertEqual(len(self.calls), 1)
        clock[0] = 16.0
        self.proxy.request("GET", "skills", "currency=USD")
        self.assertEqual(len(self.calls), 2)
        self.proxy.request("GET", "orders/one")
        self.proxy.request("GET", "orders/one")
        self.assertEqual(len(self.calls), 4)

    def test_write_invalidates_cached_reads(self):
        self.proxy.request("GET", "robot/skills")
        self.proxy.request("GET", "robot/skills")
        self.assertEqual(len(self.calls), 1)
        self.proxy.request("DELETE", "robot/skills/a~b")
        self.proxy.request("GET", "robot/skills")
        self.assertEqual(len(self.calls), 3)

    def test_request_and_response_limits(self):
        status, _, _ = self.proxy.request("POST", "robot/checkout", body=b"x" * 4096)
        self.assertEqual(status, 413)
        self.proxy.opener = lambda request, timeout: Reply(b"x" * (256 * 1024 + 1))
        status, _, body = self.proxy.request("GET", "skills")
        self.assertEqual((status, body), (502, b"gateway response too large"))

    def test_gateway_and_network_errors_are_safe_502s(self):
        error = urllib.error.HTTPError("http://gateway.test/v1/skills", 403, "no", {}, io.BytesIO(b'{"error":"owned"}'))
        self.proxy.opener = lambda request, timeout: (_ for _ in ()).throw(error)
        status, _, body = self.proxy.request("GET", "skills")
        self.assertEqual((status, body), (502, b'{"error":"owned"}'))
        self.proxy.opener = lambda request, timeout: (_ for _ in ()).throw(OSError("offline"))
        status, _, body = self.proxy.request("GET", "skills")
        self.assertEqual((status, body), (502, b"gateway unreachable"))

    def test_robot_routes_say_when_the_robot_is_not_enrolled(self):
        manager = Manager()
        manager.enrollment_state = "disabled"
        manager.error = ""
        manager.is_activated = lambda: False
        def refuse(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "no", {}, io.BytesIO(b'{"error":"robot not found"}'))
        proxy = MarketplaceProxy(manager, opener=refuse)
        status, ctype, body = proxy.request("POST", "robot/checkout", body=b"{}")
        j = json.loads(body)
        self.assertEqual((status, ctype), (502, "application/json"))
        self.assertIn("not registered with the MangDang cloud", j["error"])
        self.assertIn('"enroll": true', j["error"])
        self.assertIn("robot not found", j["gateway"])
        status, _, body = proxy.request("GET", "skills")                 # the catalog: the gateway's own error
        self.assertEqual((status, body), (502, b'{"error":"robot not found"}'))
        manager.is_activated = lambda: True                               # enrolled: the gateway's own error
        status, _, body = proxy.request("POST", "robot/checkout", body=b"{}")
        self.assertEqual((status, body), (502, b'{"error":"robot not found"}'))
        manager.is_activated = lambda: False
        manager.enrollment_state = "identity_conflict"
        status, _, body = proxy.request("POST", "robot/deploy", body=b"{}")
        self.assertIn("identity conflict", json.loads(body)["error"])

    def test_deploy_uses_extended_timeout(self):
        self.proxy.request("POST", "robot/deploy", body=b"{}")
        self.assertEqual(self.calls[-1][1], 180)
        self.proxy.request("GET", "skills")
        self.assertEqual(self.calls[-1][1], 30)


if __name__ == "__main__":
    unittest.main()
