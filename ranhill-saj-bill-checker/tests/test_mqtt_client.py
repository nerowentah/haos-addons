"""The MQTT publisher with the real paho-mqtt library, against a small broker on this machine."""

from __future__ import annotations

import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import BinaryIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import mqtt_pub

TIMEOUT = 10
# MQTT 3.1.1 packet types (the high four bits of the first byte)
CONNECT, PUBLISH, SUBSCRIBE, DISCONNECT = 1, 3, 8, 14
CONNACK, PUBACK, SUBACK = b"\x20\x02\x00", b"\x40\x02", b"\x90\x03"


def read_packet(stream: BinaryIO) -> tuple[int, bytes]:
    """The next packet's first byte and body."""

    first, length, shift = stream.read(1)[0], 0, 0
    while True:
        byte = stream.read(1)[0]
        length |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return first, stream.read(length)


def field(text: str) -> bytes:
    data = text.encode()
    return len(data).to_bytes(2, "big") + data


class Broker(threading.Thread):
    """Serves one client, and says Home Assistant came online once it subscribes."""

    def __init__(self, return_code: int = 0) -> None:
        super().__init__(daemon=True)
        self.return_code = return_code
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self.listener.getsockname()[1]
        self.connect = b""
        self.subscribed = b""
        self.published: list[tuple[str, str, bool]] = []

    def run(self) -> None:
        connection, _ = self.listener.accept()
        self.listener.close()
        connection.settimeout(TIMEOUT)
        with connection, connection.makefile("rb") as stream:
            while True:
                first, body = read_packet(stream)
                kind = first >> 4
                if kind == CONNECT:
                    self.connect = body
                    connection.sendall(CONNACK + bytes([self.return_code]))
                    if self.return_code:
                        return
                elif kind == SUBSCRIBE:
                    self.subscribed = body[2:]
                    online = field(mqtt_pub.HA_STATUS_TOPIC) + b"online"
                    connection.sendall(SUBACK + body[:2] + b"\x00" + bytes([PUBLISH << 4, len(online)]) + online)
                elif kind == PUBLISH:  # always QoS 1: topic, packet id, payload
                    end = 2 + int.from_bytes(body[:2], "big")
                    self.published.append((body[2:end].decode(), body[end + 2 :].decode(), bool(first & 1)))
                    connection.sendall(PUBACK + body[end : end + 2])
                elif kind == DISCONNECT:
                    return


class PublisherTest(unittest.TestCase):
    def test_connects_publishes_and_goes_offline(self) -> None:
        broker = Broker()
        broker.start()
        online = threading.Semaphore(0)
        publisher = mqtt_pub.Publisher(mqtt_pub.Broker("127.0.0.1", broker.port, "someone", "pw"), online.release)
        publisher.start(TIMEOUT)
        self.addCleanup(publisher.stop)
        self.assertTrue(publisher.connected)
        # Once for the connection, once for Home Assistant's own "online" message.
        self.assertTrue(online.acquire(timeout=TIMEOUT))
        self.assertTrue(online.acquire(timeout=TIMEOUT))
        publisher.publish_json("test/state", {"value": 1})
        publisher.stop()
        broker.join(TIMEOUT)

        self.assertFalse(broker.is_alive())
        self.assertFalse(publisher.connected)
        will = field(mqtt_pub.AVAILABILITY_TOPIC) + field("offline")
        self.assertTrue(broker.connect.endswith(will + field("someone") + field("pw")))
        self.assertTrue(broker.subscribed.startswith(field(mqtt_pub.HA_STATUS_TOPIC)))
        self.assertEqual(
            broker.published,
            [
                (mqtt_pub.AVAILABILITY_TOPIC, "online", True),
                ("test/state", '{"value":1}', True),
                (mqtt_pub.AVAILABILITY_TOPIC, "offline", True),
            ],
        )

    def test_refused_login_is_not_a_connection(self) -> None:
        broker = Broker(return_code=5)  # not authorised
        broker.start()
        publisher = mqtt_pub.Publisher(mqtt_pub.Broker("127.0.0.1", broker.port), lambda: self.fail("not connected"))
        with self.assertLogs(mqtt_pub.__name__, "ERROR") as logs:
            publisher.start(0.1)
            deadline = time.monotonic() + TIMEOUT
            while not logs.output and time.monotonic() < deadline:
                time.sleep(0.01)
            publisher.stop()
        self.assertIn("MQTT connection refused", logs.output[0])
        self.assertFalse(publisher.connected)

    def test_tls_broker_is_accepted(self) -> None:
        publisher = mqtt_pub.Publisher(mqtt_pub.Broker("127.0.0.1", ssl=True), lambda: None)
        self.assertFalse(publisher.connected)


if __name__ == "__main__":
    unittest.main()
