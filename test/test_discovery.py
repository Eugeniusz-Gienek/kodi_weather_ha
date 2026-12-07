"""Finding HA on the network: mDNS answers (built by hand, like HA's zeroconf sends them),
a fake mDNS responder, and probing candidate addresses against the fake HA."""
import socket
import struct
import threading
import unittest

import _bench  # noqa: F401  (fake Kodi modules on the path)
from fake_ha import FakeHA
from lib.homeassistant._discovery import (
    SERVICE, build_query, find_home_assistants, parse_response, query_mdns
)


def _name(name):
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"


def _rr(name_bytes, rtype, data):
    return name_bytes + struct.pack(">HHIH", rtype, 0x8001, 120, len(data)) + data


def ha_answer(location="Home", uuid="0123abcd", port=8123, ip="192.168.1.10", internal_url="",
              compress=True):
    """An mDNS answer shaped like HA's: PTR in answers; SRV, TXT, A as additional records."""
    instance = "%s.%s" % (location, SERVICE)
    host = "%s.local" % uuid
    header = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 3)
    ptr_name = _name(SERVICE)
    # the PTR's target is written out once; later records point back at it (name compression)
    instance_offset = 12 + len(ptr_name) + 10
    ptr = _rr(ptr_name, 12, _name(instance))
    instance_ref = struct.pack(">H", 0xC000 | instance_offset) if compress else _name(instance)
    srv = _rr(instance_ref, 33, struct.pack(">HHH", 0, 0, port) + _name(host))
    txt_items = {"location_name": location, "uuid": uuid, "version": "2026.12.1",
                 "internal_url": internal_url, "external_url": "", "base_url": internal_url}
    txt_data = b"".join(bytes([len(e)]) + e for e in ("%s=%s" % kv for kv in txt_items.items()) for e in [e.encode()])
    txt = _rr(instance_ref, 16, txt_data)
    a = _rr(_name(host), 1, socket.inet_aton(ip))
    return header + ptr + srv + txt + a


class TestParsing(unittest.TestCase):
    def test_query_asks_for_the_ha_service(self):
        q = build_query(query_id=7)
        self.assertEqual(struct.unpack(">HHHHHH", q[:12]), (7, 0, 1, 0, 0, 0))
        self.assertIn(b"\x0f_home-assistant\x04_tcp\x05local\x00", q)

    def test_typical_answer(self):
        found = parse_response(ha_answer(), sender="192.168.1.10")
        self.assertEqual(len(found), 1)
        a = found[0]
        self.assertEqual((a.uuid, a.port, a.addresses), ("0123abcd", 8123, ["192.168.1.10"]))
        self.assertEqual(a.properties["location_name"], "Home")
        self.assertEqual(a.candidate_urls(), ["http://192.168.1.10:8123"])

    def test_internal_url_comes_first(self):
        a = parse_response(ha_answer(internal_url="https://ha.home.lan:8443"), sender="192.168.1.10")[0]
        self.assertEqual(a.candidate_urls(), ["https://ha.home.lan:8443", "http://192.168.1.10:8123"])

    def test_without_compression_too(self):
        self.assertEqual(len(parse_response(ha_answer(compress=False))), 1)

    def test_garbage_never_raises(self):
        good = ha_answer()
        for broken in (b"", b"\x00" * 5, good[:20], good[:-3], b"\xff" * 64, good[:12] + b"\xc0\x0c" * 30):
            with self.subTest(broken=broken[:16]):
                self.assertIsInstance(parse_response(broken), list)

    def test_randomly_corrupted_answers_never_raise(self):
        import random
        rng, good = random.Random(5353), bytearray(ha_answer(internal_url="http://ha:8123"))
        for _ in range(3000):
            packet = bytearray(good)
            for _ in range(rng.randint(1, 8)):
                packet[rng.randrange(len(packet))] = rng.randrange(256)
            if rng.random() < 0.3:
                packet = packet[:rng.randrange(len(packet))]
            found = parse_response(bytes(packet))
            for announcement in found:
                announcement.candidate_urls()

    def test_other_services_are_ignored(self):
        other = ha_answer().replace(b"\x0f_home-assistant", b"\x0f_some-printer00")
        self.assertEqual(parse_response(other), [])


class TestMdnsQuery(unittest.TestCase):
    def test_answer_comes_back_to_our_port(self):
        responder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        responder.bind(("127.0.0.1", 0))
        responder.settimeout(5)

        def answer_once():
            query, sender = responder.recvfrom(9000)
            if b"_home-assistant" in query:
                responder.sendto(ha_answer(ip="127.0.0.1"), sender)
        threading.Thread(target=answer_once, daemon=True).start()
        found = query_mdns(timeout=1.0, target=responder.getsockname())
        responder.close()
        self.assertEqual([a.uuid for a in found], ["0123abcd"])

    def test_no_network_is_just_nothing_found(self):
        self.assertEqual(query_mdns(timeout=0.3, target=("127.0.0.1", 1)), [])


class TestFinding(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()

    def tearDown(self):
        self.ha.stop()

    def find(self, *candidates):
        return find_home_assistants(candidates, use_mdns=False, usual=())

    def test_only_real_ha_is_offered(self):
        found = self.find("http://127.0.0.1:1", self.ha.url)
        self.assertEqual([f.url for f in found], [self.ha.url])

    def test_not_ha_is_not_offered(self):
        self.ha.raw["/auth/providers"] = (200, "<html>router</html>", "text/html")
        self.assertEqual(self.find(self.ha.url), [])

    def test_ha_that_was_never_set_up_still_counts_as_found(self):
        self.ha.onboarded = False
        found = self.find(self.ha.url)
        self.assertEqual(found[0].finding, "not_onboarded")

    def test_announced_ha_with_untrusted_certificate_still_counts(self):
        from unittest import mock
        from lib.homeassistant._discovery import Announcement
        with FakeHA(tls=True) as tls_ha:
            port = int(tls_ha.url.rsplit(":", 1)[1])
            announced = Announcement(instance="Dom._home-assistant._tcp.local", port=port, addresses=["127.0.0.1"],
                                     properties={"uuid": "u1", "location_name": "Dom", "internal_url": tls_ha.url})
            with mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[announced]):
                found = find_home_assistants(usual=())
                self.assertEqual([(f.name, f.finding) for f in found], [("Dom", "certificate")])
                found = find_home_assistants(usual=(), check_ssl=False)
                self.assertEqual([(f.url, f.finding) for f in found], [(tls_ha.url, "ok")])

    def test_unannounced_address_with_bad_certificate_is_not_offered(self):
        with FakeHA(tls=True) as tls_ha:
            self.assertEqual(find_home_assistants([tls_ha.url], use_mdns=False, usual=()), [])

    def announced(self, uuid="u-dom", url=None):
        from lib.homeassistant._discovery import Announcement
        port = int((url or self.ha.url).rsplit(":", 1)[1])
        return Announcement(instance="Dom._home-assistant._tcp.local", port=port, addresses=["127.0.0.1"],
                            properties={"uuid": uuid, "location_name": "Dom"})

    def test_find_by_uuid_after_the_ip_changed(self):
        from unittest import mock
        from lib.homeassistant import find_by_uuid
        with mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[self.announced()]):
            self.assertEqual(find_by_uuid("u-dom").url, "http://127.0.0.1:%s" % self.ha.url.rsplit(":", 1)[1])
            self.assertIsNone(find_by_uuid("u-someone-elses"))
            self.assertIsNone(find_by_uuid(""))

    def test_learn_which_ha_answers_at_an_address(self):
        from unittest import mock
        from lib.homeassistant import uuid_for
        port = self.ha.url.rsplit(":", 1)[1]
        with mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[self.announced()]):
            self.assertEqual(uuid_for(self.ha.url), "u-dom")
            self.assertEqual(uuid_for("http://localhost:%s" % port), "u-dom")      # same box, other name
            self.assertEqual(uuid_for("http://127.0.0.1:1"), "")

    def test_same_ha_by_two_names_counts_once(self):
        port = self.ha.url.rsplit(":", 1)[1]
        found = self.find(self.ha.url, "http://localhost:%s" % port, "127.0.0.1:%s" % port)
        self.assertEqual(len(found), 1)


if __name__ == "__main__":
    unittest.main()
