import unittest
from unittest.mock import MagicMock, patch

from service_client import ServiceClient, ServiceError, validate_base_url
from surreal_cache import SurrealTranscriptCache, _record_key


class TestServiceClientAndCache(unittest.TestCase):
    def test_validate_base_url_allows_https_localhost_and_cluster_svc(self):
        self.assertEqual(validate_base_url("https://wa.celsiusaray.com/"), "https://wa.celsiusaray.com")
        self.assertEqual(validate_base_url("http://127.0.0.1:8088"), "http://127.0.0.1:8088")
        self.assertEqual(
            validate_base_url("http://whatsapp.whatsapp.svc:8088"),
            "http://whatsapp.whatsapp.svc:8088",
        )
        self.assertEqual(
            validate_base_url("http://whatsapp.whatsapp.svc.cluster.local:8088"),
            "http://whatsapp.whatsapp.svc.cluster.local:8088",
        )
        with self.assertRaises(ServiceError):
            validate_base_url("http://example.com:8088")

    def test_record_key_is_deterministic_and_safe(self):
        k1 = _record_key("123@lid", "MSG1")
        k2 = _record_key("123@lid", "MSG1")
        k3 = _record_key("123@lid", "MSG2")
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k3)
        self.assertTrue(k1.startswith("t_"))

    @patch("surreal_cache.requests.post")
    def test_surreal_cache_get_and_put(self, mock_post):
        signin_resp = MagicMock()
        signin_resp.status_code = 200
        signin_resp.json.return_value = {"token": "jwt-test-token"}

        sql_resp = MagicMock()
        sql_resp.status_code = 200
        sql_resp.json.return_value = [{"status": "OK", "result": [{"text": "hola mundo", "sha256": "abc"}]}]

        mock_post.side_effect = [signin_resp, sql_resp, sql_resp]

        cache = SurrealTranscriptCache("http://surrealdb.surrealdb.svc:8000", "whatsapp", "secret")
        hit = cache.get("123@lid", "MSG1")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["text"], "hola mundo")

        ok = cache.put("123@lid", "MSG1", "abc", "hola mundo", "es", 420)
        self.assertTrue(ok)

    @patch("service_client.requests.get")
    def test_get_media_bytes_cluster_mode(self, mock_get):
        resp = MagicMock()
        resp.status_code = 200
        resp.content = b"OggS-audio"
        resp.headers = {"Content-Type": "audio/ogg", "X-Media-SHA256": "deadbeef"}
        mock_get.return_value = resp

        with patch.dict("os.environ", {"WA_SERVICE_TOKEN": "tok123"}, clear=True):
            client = ServiceClient("http://whatsapp.whatsapp.svc:8088")
            data, ct, sha = client.get_media_bytes("MSG1", "123@lid")
            self.assertEqual(data, b"OggS-audio")
            self.assertEqual(ct, "audio/ogg")
            self.assertEqual(sha, "deadbeef")


if __name__ == "__main__":
    unittest.main()
