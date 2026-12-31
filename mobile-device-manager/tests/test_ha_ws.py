"""The Home Assistant connection with the real websocket-client library, against a server on this machine."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from typing import BinaryIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))

import ha_ws

TIMEOUT = 10
LOGIN = "test-login"
HANDSHAKE_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455


class HomeAssistant(threading.Thread):
    """Serves one client like Home Assistant: the login, then ``reply`` as the result of every command."""

    def __init__(self, reply: object = None, status: str = "101 Switching Protocols") -> None:
        super().__init__(daemon=True)
        self.reply = reply
        self.status = status
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"ws://127.0.0.1:{self.listener.getsockname()[1]}/core/websocket"
        self.received: list[dict[str, object]] = []

    def run(self) -> None:
        connection, _ = self.listener.accept()
        self.listener.close()
        connection.settimeout(TIMEOUT)
        with connection, connection.makefile("rb") as stream:
            headers = {}
            while line := stream.readline().strip():
                name, _, value = line.partition(b": ")
                headers[name.lower()] = value
            digest = hashlib.sha1(headers[b"sec-websocket-key"] + HANDSHAKE_GUID, usedforsecurity=False).digest()
            connection.sendall(
                f"HTTP/1.1 {self.status}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {base64.b64encode(digest).decode()}\r\n\r\n".encode()
            )
            if not self.status.startswith("101"):
                return
            self.send(connection, {"type": "auth_required"})
            login = self.receive(stream)
            accepted = login == {"type": "auth", "access_token": LOGIN}
            self.send(connection, {"type": "auth_ok" if accepted else "auth_invalid"})
            while accepted and (message := self.receive(stream)) is not None:
                self.received.append(message)
                self.send(connection, {"id": 0, "type": "event"})  # unrelated; the client must skip it
                self.send(connection, {"id": message["id"], "success": True, "result": self.reply})

    @staticmethod
    def send(connection: socket.socket, message: dict[str, object]) -> None:
        data = json.dumps(message).encode()
        connection.sendall(b"\x81" + bytes([len(data)]) + data)  # one text frame, under 126 bytes

    @staticmethod
    def receive(stream: BinaryIO) -> dict[str, object] | None:
        """The next text message, or None once the client closes."""

        opcode, length = stream.read(2)
        if opcode != 0x81:
            return None
        length &= 0x7F
        if length == 126:
            length = int.from_bytes(stream.read(2), "big")
        mask = stream.read(4)
        data = bytes(byte ^ mask[index % 4] for index, byte in enumerate(stream.read(length)))
        message = json.loads(data)
        assert isinstance(message, dict)
        return message


class HaSocketTest(unittest.TestCase):
    def test_logs_in_and_calls(self) -> None:
        server = HomeAssistant(reply=[{"id": "d1"}])
        server.start()
        with ha_ws.HaSocket(LOGIN, server.url) as client:
            self.assertEqual(client.call("config/device_registry/list"), [{"id": "d1"}])
            # Longer than 125 bytes, so the frame needs the extended length.
            client.call("config/device_registry/update", device_id="d1", name_by_user="x" * 200)
        server.join(TIMEOUT)
        self.assertFalse(server.is_alive())
        self.assertEqual(
            server.received,
            [
                {"id": 1, "type": "config/device_registry/list"},
                {"id": 2, "type": "config/device_registry/update", "device_id": "d1", "name_by_user": "x" * 200},
            ],
        )

    def test_wrong_token_is_reported(self) -> None:
        server = HomeAssistant()
        server.start()
        with self.assertRaisesRegex(ha_ws.WsError, "authentication failed"), ha_ws.HaSocket("wrong", server.url):
            self.fail("logged in")

    def test_library_errors_become_ws_errors(self) -> None:
        server = HomeAssistant(status="502 Bad Gateway")  # Home Assistant is restarting
        server.start()
        with self.assertRaisesRegex(ha_ws.WsError, "502 Bad Gateway"), ha_ws.HaSocket(LOGIN, server.url):
            self.fail("connected")


if __name__ == "__main__":
    unittest.main()
