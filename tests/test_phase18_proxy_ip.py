"""Phase 18: proxy-aware client IP. X-Forwarded-For is trusted only from explicitly configured proxy addresses; spoofed entries,
untrusted peers and malformed headers never change the address used for rate limits and session records."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from tests.saas_helpers import SaasEnv
from saas.config import SaasSettings
from saas.security import client_ip, parse_trusted_proxies

EDGE = parse_trusted_proxies(["172.30.0.10/32"])
CHAIN = parse_trusted_proxies(["10.0.1.0/24", "172.30.0.10/32"])


class ClientIpTests(unittest.TestCase):
    def test_trusted_proxy(self) -> None:
        self.assertEqual(client_ip("172.30.0.10", "203.0.113.7", EDGE), "203.0.113.7")

    def test_untrusted_peer_cannot_set_the_header(self) -> None:
        self.assertEqual(client_ip("198.51.100.9", "203.0.113.7", EDGE), "198.51.100.9")
        self.assertEqual(client_ip("172.30.0.11", "203.0.113.7", EDGE), "172.30.0.11")      # neighbour, not the proxy

    def test_spoofed_left_entries_are_ignored(self) -> None:
        # the client sent "X-Forwarded-For: 1.1.1.1, 127.0.0.1"; the trusted proxy appended the real address
        self.assertEqual(client_ip("172.30.0.10", "1.1.1.1, 127.0.0.1, 203.0.113.7", EDGE), "203.0.113.7")

    def test_multiple_trusted_hops(self) -> None:
        # client -> CDN/ALB (10.0.1.5) -> edge (172.30.0.10) -> app
        self.assertEqual(client_ip("172.30.0.10", "203.0.113.7, 10.0.1.5", CHAIN), "203.0.113.7")
        self.assertEqual(client_ip("172.30.0.10", "6.6.6.6, 203.0.113.7, 10.0.1.5", CHAIN), "203.0.113.7")

    def test_malformed_and_empty_headers(self) -> None:
        self.assertEqual(client_ip("172.30.0.10", "", EDGE), "172.30.0.10")
        self.assertEqual(client_ip("172.30.0.10", "not-an-ip", EDGE), "172.30.0.10")
        self.assertEqual(client_ip("172.30.0.10", "203.0.113.7, garbage", EDGE), "172.30.0.10")
        self.assertEqual(client_ip("172.30.0.10", "[2001:db8::1]", EDGE), "2001:db8::1")
        self.assertEqual(client_ip(None, "203.0.113.7", EDGE), "unknown")
        self.assertEqual(client_ip("172.30.0.10", ",".join(["203.0.113.7"] + ["172.30.0.10"] * 50), EDGE), "203.0.113.7")

    def test_dangerous_configuration_is_refused(self) -> None:
        from saas.crypto import CredentialCipher

        base = dict(mode="saas", environment="staging", database_url="postgresql://x", token_encryption_keys=[CredentialCipher.generate_key()],
                    session_secret="pZ7wq2Lr9Xv4Tn8Ks3Jm6Hb1Gd5Fc0Ae" * 2, cors_origins=["https://s.test"], public_base_url="https://s.test",   # secret-scan: allow (fake test value)
                    platform_max_total_spend_usd=1.0)
        self.assertTrue(any("must not trust every" in p for p in SaasSettings(**base, trusted_proxy_cidrs=["0.0.0.0/0"]).validate()))
        self.assertTrue(any("invalid" in p for p in SaasSettings(**base, trusted_proxy_cidrs=["10.0.0.300/8"]).validate()))
        self.assertFalse(any("TRUSTED_PROXY" in p for p in SaasSettings(**base, trusted_proxy_cidrs=["172.30.0.10/32"]).validate()))


class RateLimitBehindProxyTests(unittest.TestCase):
    """End to end: login rate limits are per real client behind the trusted edge, and spoofing cannot dodge them."""

    def setUp(self) -> None:
        self.env = SaasEnv()
        self.env.settings.trusted_proxy_cidrs = ["172.30.0.10/32"]
        from saas.web import create_app

        self.app = create_app(self.env.platform)

    def tearDown(self) -> None:
        self.env.close()

    def login_attempts(self, peer: str, xff: str | None, n: int) -> list[int]:
        c = TestClient(self.app, base_url="https://app.test", client=(peer, 40000))
        headers = {"x-forwarded-for": xff} if xff else {}
        # one email per test call: login is ALSO limited per email address, which this test is not about
        email = f"{peer.replace('.', '-')}-{(xff or 'none').replace('.', '-')}@example.com"
        return [c.post("/api/auth/login", json={"email": email, "password": "wrong-password-1"}, headers=headers).status_code for _ in range(n)]

    def test_clients_behind_the_edge_have_separate_limits(self) -> None:
        self.assertEqual(self.login_attempts("172.30.0.10", "203.0.113.1", 10).count(429), 0)   # 10 per minute per client
        self.assertEqual(self.login_attempts("172.30.0.10", "203.0.113.1", 1), [429])          # this client is now limited
        self.assertEqual(self.login_attempts("172.30.0.10", "203.0.113.2", 1), [401])          # a different client is not

    def test_spoofing_from_an_untrusted_peer_does_not_reset_the_limit(self) -> None:
        for i in range(10):
            self.login_attempts("198.51.100.9", f"192.0.2.{i}", 1)                             # rotating fake XFF (and emails)
        self.assertEqual(self.login_attempts("198.51.100.9", "192.0.2.99", 1), [429])           # still one IP bucket: the real peer


if __name__ == "__main__":
    unittest.main()
