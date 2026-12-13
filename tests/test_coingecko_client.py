"""Provider adapter failures should become domain errors and preserve cache behavior."""
import unittest

from domain.exceptions import UpstreamServiceError
from infrastructure.coingecko_client import CoinGeckoClient


class FakeResponse:
    def __init__(self, payload=None, error=None):
        self.status_code = 200
        self.headers = {}
        self.payload = payload
        self.error = error

    def json(self):
        if self.error:
            raise self.error
        return self.payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def get(self, url, params, timeout):
        self.calls += 1
        return self.response


class CoinGeckoClientTests(unittest.TestCase):
    def test_invalid_json_maps_to_upstream_error(self):
        client = CoinGeckoClient(max_retries=0)
        client._session = FakeSession(FakeResponse(error=ValueError("invalid JSON")))
        with self.assertRaisesRegex(UpstreamServiceError, "invalid JSON"):
            client._get("/search")

    def test_unexpected_json_value_maps_to_upstream_error(self):
        client = CoinGeckoClient(max_retries=0)
        client._session = FakeSession(FakeResponse(payload=None))
        with self.assertRaisesRegex(UpstreamServiceError, "unexpected JSON"):
            client._get("/search")

    def test_valid_result_is_cached(self):
        client = CoinGeckoClient(max_retries=0)
        session = FakeSession(FakeResponse(payload={"coins": []}))
        client._session = session
        self.assertEqual(client._get("/search", {"query": "btc"}), {"coins": []})
        self.assertEqual(client._get("/search", {"query": "btc"}), {"coins": []})
        self.assertEqual(session.calls, 1)
