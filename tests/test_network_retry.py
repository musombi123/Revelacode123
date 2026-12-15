import json
import unittest
import urllib.error

from vorax.network import CircuitBreaker, CircuitOpenError, NetworkError, request_json


class FakeResponse:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return json.dumps(self.payload).encode("utf-8")


class NetworkRetryTests(unittest.TestCase):
    def test_retries_transport_failure_then_succeeds(self):
        calls = {"count": 0}

        def opener(request, timeout):
            calls["count"] += 1
            if calls["count"] == 1:
                raise urllib.error.URLError("offline")
            return FakeResponse({"status": "ok"})

        result = request_json(
            "https://example.test/health",
            opener=opener,
            sleeper=lambda _: None,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(calls["count"], 2)

    def test_accepts_json_array_payloads_for_metadata_endpoints(self):
        class ArrayResponse(FakeResponse):
            def read(self, size=-1):
                return json.dumps([{"id": "org/model-a"}]).encode("utf-8")

        result = request_json(
            "https://example.test/api/models",
            opener=lambda *a, **k: ArrayResponse([]),
        )
        self.assertEqual(result[0]["id"], "org/model-a")

    def test_rejects_response_above_configured_size_limit(self):
        with self.assertRaises(NetworkError):
            request_json(
                "https://example.test/health",
                max_response_bytes=4,
                opener=lambda *a, **k: FakeResponse({"status": "ok"}),
                sleeper=lambda _: None,
            )

    def test_caps_network_timeout(self):
        with self.assertRaises(ValueError):
            request_json("https://example.test/health", timeout=31, opener=lambda *a, **k: None)

    def test_includes_response_headers_when_requested(self):
        class HeaderResponse(FakeResponse):
            headers = {"Link": '<https://example.test?page=2>; rel="next"'}

        result, headers = request_json(
            "https://example.test/health",
            include_headers=True,
            opener=lambda *a, **k: HeaderResponse({"status": "ok"}),
        )
        self.assertEqual(result["status"], "ok")
        self.assertIn("Link", headers)

    def test_rejects_plain_http(self):
        with self.assertRaises(NetworkError):
            request_json("http://example.test/health", opener=lambda *a, **k: None)

    def test_non_retryable_http_404_does_not_open_the_circuit(self):
        breaker = CircuitBreaker()
        def not_found(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)
        with self.assertRaises(NetworkError):
            request_json(
                "https://example.test/weekly-report.json",
                breaker=breaker,
                attempts=1,
                opener=not_found,
            )
        self.assertEqual(breaker.snapshot()["failures_in_window"], 0)
        self.assertFalse(breaker.snapshot()["open"])

    def test_http_error_includes_safe_server_detail_without_credentials(self):
        breaker = CircuitBreaker()
        body = json.dumps({
            "detail": "Authenticated VORAX Child required; x-child-key=super-secret-value"
        }).encode("utf-8")

        def forbidden(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 403, "forbidden", {}, __import__("io").BytesIO(body)
            )

        with self.assertRaisesRegex(NetworkError, "HTTP 403: Authenticated VORAX Child required") as caught:
            request_json(
                "https://example.test/vorax/cycle/pending",
                breaker=breaker,
                attempts=1,
                opener=forbidden,
            )
        self.assertNotIn("super-secret-value", str(caught.exception))
        self.assertEqual(breaker.snapshot()["failures_in_window"], 0)

    def test_retryable_server_error_counts_toward_the_circuit(self):
        breaker = CircuitBreaker()
        def unavailable(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 503, "unavailable", {}, None)
        with self.assertRaises(NetworkError):
            request_json(
                "https://example.test/health",
                breaker=breaker,
                attempts=1,
                opener=unavailable,
            )
        self.assertGreaterEqual(breaker.snapshot()["failures_in_window"], 1)

    def test_circuit_opens_after_five_failures_in_ten_minutes(self):
        now = {"value": 10.0}
        breaker = CircuitBreaker(clock=lambda: now["value"])
        for _ in range(5):
            breaker.record_failure()
        self.assertTrue(breaker.snapshot()["open"])
        with self.assertRaises(CircuitOpenError):
            breaker.before_request()
        now["value"] += 61
        breaker.before_request()
        breaker.record_success()
        self.assertFalse(breaker.snapshot()["open"])


if __name__ == "__main__":
    unittest.main()
