import os
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import main


class DeploymentConfigurationTests(unittest.TestCase):
    def test_azure_proxy_trust_is_limited_to_static_caddy_address(self):
        root = Path(__file__).resolve().parents[2]
        compose = (root / "docker-compose.azure.yml").read_text(encoding="utf-8")
        dockerfile = (root / "backend" / "Dockerfile").read_text(encoding="utf-8")
        caddyfile = (root / "Caddyfile.azure").read_text(encoding="utf-8")

        self.assertIn("FORWARDED_ALLOW_IPS: 172.30.250.2", compose)
        self.assertIn("ipv4_address: 172.30.250.2", compose)
        self.assertIn("subnet: 172.30.250.0/24", compose)
        self.assertIn("image: caddy:2.11.9-alpine", compose)
        self.assertIn("--proxy-headers", dockerfile)
        self.assertIn("--forwarded-allow-ips", dockerfile)
        self.assertIn("request_body", caddyfile)
        self.assertIn("max_size 105906176", caddyfile)

    def test_uvicorn_proxy_middleware_uses_forwarded_ip_only_from_trusted_caddy(self):
        trusted_proxy = "172.30.250.2"

        async def run_middleware(peer_ip):
            observed = {}

            async def application(scope, receive, send):
                observed["client"] = scope["client"]
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b""})

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(_message):
                return None

            middleware = ProxyHeadersMiddleware(application, trusted_hosts=trusted_proxy)
            scope = {
                "type": "http",
                "scheme": "http",
                "server": ("backend", 8000),
                "client": (peer_ip, 50000),
                "headers": [(b"x-forwarded-for", b"198.51.100.23")],
                "method": "GET",
                "path": "/health",
                "raw_path": b"/health",
                "query_string": b"",
                "http_version": "1.1",
            }
            await middleware(scope, receive, send)
            return observed["client"]

        import asyncio

        self.assertEqual(asyncio.run(run_middleware(trusted_proxy)), ("198.51.100.23", 0))
        self.assertEqual(asyncio.run(run_middleware("172.30.250.3")), ("172.30.250.3", 50000))

    def test_vercel_origin_is_allowed_without_trailing_slash(self):
        with patch.dict(os.environ, {
            "FRONTEND_URL": "https://trustshare-ten.vercel.app",
            "CORS_ALLOWED_ORIGINS": " https://trustshare-ten.vercel.app/ , https://preview.example.test/ ",
        }):
            self.assertEqual(
                main.configured_cors_origins(),
                ["https://trustshare-ten.vercel.app", "https://preview.example.test"],
            )

    def test_cors_uses_frontend_url_when_explicit_list_is_empty(self):
        with patch.dict(os.environ, {
            "FRONTEND_URL": "https://trustshare-ten.vercel.app/",
            "CORS_ALLOWED_ORIGINS": "",
        }):
            self.assertEqual(main.configured_cors_origins(), ["https://trustshare-ten.vercel.app"])

    def test_health_is_a_liveness_probe(self):
        self.assertEqual(main.health(), {"status": "healthy"})

    def test_readiness_reports_service_status_without_connecting_to_real_services(self):
        class Connection:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, _statement):
                return None

        with patch.object(main.mysql_engine, "connect", return_value=Connection()), \
             patch.object(main.mongo_client.admin, "command"), \
             patch.object(main.redis_client, "ping"):
            self.assertEqual(main.readiness(), {
                "status": "ready",
                "services": {"mysql": "healthy", "mongodb": "healthy", "redis": "healthy"},
            })

    def test_readiness_returns_503_without_exposing_connection_errors(self):
        with patch.object(main.mysql_engine, "connect", side_effect=RuntimeError("private connection detail")), \
             patch.object(main.mongo_client.admin, "command"), \
             patch.object(main.redis_client, "ping"):
            with self.assertRaises(HTTPException) as caught:
                main.readiness()
        self.assertEqual(caught.exception.status_code, 503)
        self.assertNotIn("private connection detail", str(caught.exception.detail))
        self.assertEqual(caught.exception.detail["services"]["mysql"], "unavailable")

    def test_run_module_uses_port_and_production_uvicorn_options(self):
        with patch.dict(os.environ, {"PORT": "8123"}), patch("uvicorn.run") as run:
            runpy.run_module("app.run", run_name="__main__")
        run.assert_called_once_with("app.main:app", host="0.0.0.0", port=8123, reload=False)


if __name__ == "__main__":
    unittest.main()
