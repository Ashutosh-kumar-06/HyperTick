import json
import os
import urllib.error
import urllib.parse
import unittest
from email.message import Message
from unittest.mock import patch

from scripts.data_sources import alpaca_client
from scripts.data_sources.alpaca_client import AlpacaAPIError, AlpacaClient, alpaca_timestamp


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.payload


def client(**kwargs):
    with patch.object(alpaca_client, "load_root_env"):
        return AlpacaClient("key-id-test", "secret-test", **kwargs)


class AlpacaClientTests(unittest.TestCase):
    def test_trade_pagination_fetches_all_pages_in_order(self):
        api = client(page_limit=1)
        responses = [
            Response({"trades": {"SPY": [{"t": "2024-01-03T14:30:00.000000001Z", "p": 1}]}, "next_page_token": "next"}),
            Response({"trades": {"SPY": [{"t": "2024-01-03T14:30:00.000000002Z", "p": 2}]}, "next_page_token": None}),
        ]
        with patch.object(api._opener, "open", side_effect=responses) as request:
            rows = list(api.iter_trades("spy", "2024-01-03", "2024-01-03"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(request.call_count, 2)
        self.assertIn("page_token=next", request.call_args_list[1].args[0].full_url)
        parsed = urllib.parse.urlparse(request.call_args_list[0].args[0].full_url)
        self.assertEqual(parsed.netloc, "data.alpaca.markets")
        self.assertIn("feed=iex", parsed.query)
        self.assertEqual(alpaca_timestamp(rows[0]["t"]), 1_704_292_200_000_000_001)

    def test_quotes_bars_and_empty_pages(self):
        api = client()
        with patch.object(api._opener, "open", return_value=Response({"quotes": {"SPY": []}})):
            self.assertEqual(list(api.iter_quotes("SPY", "2024-01-03", "2024-01-03")), [])
        for kind, method, record, extra in (
            ("quotes", api.iter_quotes, {"t": "2024-01-03T14:30:00Z", "bp": 1}, {}),
            ("bars", lambda symbol, start, end: api.iter_bars(symbol, start, end, "1Min"), {"t": "2024-01-03T14:30:00Z", "o": 1}, {"timeframe": "1Min"}),
        ):
            pages = [
                Response({kind: {"SPY": [record]}, "next_page_token": "page-2"}),
                Response({kind: {"SPY": [{**record, "t": "2024-01-03T14:31:00Z"}]}}),
            ]
            with patch.object(api._opener, "open", side_effect=pages) as request:
                self.assertEqual(len(list(method("SPY", "2024-01-03", "2024-01-03"))), 2)
            self.assertEqual(request.call_count, 2)
            self.assertIn("page_token=page-2", request.call_args_list[1].args[0].full_url)
            for key, value in extra.items():
                self.assertIn(f"{key}={value}", request.call_args_list[0].args[0].full_url)

    def test_rate_limit_honors_retry_after_and_retries_are_bounded(self):
        api = client(max_retries=1)
        headers = Message()
        headers["Retry-After"] = "0"
        error = urllib.error.HTTPError("https://data.alpaca.markets", 429, "limited", headers, None)
        waits = []
        api._sleep = waits.append
        with patch.object(api._opener, "open", side_effect=[error, Response({"trades": {"SPY": []}})]):
            self.assertEqual(list(api.iter_trades("SPY", "2024-01-03", "2024-01-03")), [])
        self.assertEqual(waits, [0.0])
        with patch.object(api._opener, "open", side_effect=error):
            with self.assertRaisesRegex(AlpacaAPIError, "rate limit persisted"):
                list(api.iter_trades("SPY", "2024-01-03", "2024-01-03"))

    def test_auth_permission_server_timeout_and_bad_json_errors(self):
        for code, message in ((401, "credentials"), (403, "permissions"), (503, "unavailable")):
            api = client(max_retries=0)
            error = urllib.error.HTTPError("https://data.alpaca.markets", code, "provider text", Message(), None)
            with patch.object(api._opener, "open", side_effect=error):
                with self.assertRaisesRegex(AlpacaAPIError, message):
                    api._request_page("trades", {})
        api = client(max_retries=0)
        with patch.object(api._opener, "open", side_effect=TimeoutError()):
            with self.assertRaisesRegex(AlpacaAPIError, "Timed out"):
                api._request_page("trades", {})
        class BadJSON(Response):
            def __init__(self):
                self.payload = b"not-json"
        with patch.object(api._opener, "open", return_value=BadJSON()):
            with self.assertRaisesRegex(AlpacaAPIError, "invalid JSON"):
                api._request_page("trades", {})

    def test_server_failure_retries_and_errors_do_not_leak_credentials(self):
        api = client(max_retries=1)
        failure = urllib.error.HTTPError("https://data.alpaca.markets", 500, "secret-test", Message(), None)
        api._sleep = lambda _: None
        with patch.object(api._opener, "open", side_effect=[failure, Response({"trades": {"SPY": []}})]) as call:
            self.assertEqual(list(api.iter_trades("SPY", "2024-01-03", "2024-01-03")), [])
            headers = call.call_args_list[0].args[0].headers
        self.assertEqual(call.call_count, 2)
        self.assertEqual(headers["Apca-api-key-id"], "key-id-test")
        self.assertEqual(headers["Apca-api-secret-key"], "secret-test")
        api = client(max_retries=0)
        with patch.object(api._opener, "open", side_effect=failure):
            with self.assertRaises(AlpacaAPIError) as error:
                api._request_page("trades", {})
        self.assertNotIn("secret-test", str(error.exception))

    def test_missing_credentials_and_bad_ranges_are_rejected(self):
        with patch.object(alpaca_client, "load_root_env"), patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(AlpacaAPIError, "credentials are missing"):
                AlpacaClient()
        api = client()
        with self.assertRaisesRegex(ValueError, "earlier"):
            list(api.iter_trades("SPY", "2024-01-04", "2024-01-03"))
        with self.assertRaisesRegex(ValueError, "timezone"):
            list(api.iter_trades("SPY", "2024-01-03T10:00:00", "2024-01-03"))

    def test_connection_check_uses_latest_trade_endpoint_without_returning_credentials(self):
        api = client()
        with patch.object(api._opener, "open", return_value=Response({"symbol": "SPY", "trade": {"p": 1}})) as request:
            self.assertIsNone(api.verify_access())
        url = request.call_args.args[0].full_url
        self.assertIn("/v2/stocks/SPY/trades/latest", url)
        self.assertIn("feed=iex", url)


if __name__ == "__main__":
    unittest.main()
