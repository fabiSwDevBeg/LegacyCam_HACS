"""Simulate the authenticated LegacyCam stream used by Home Assistant."""

import argparse
import asyncio
from contextlib import suppress
from io import BytesIO
import json
import time

from PIL import Image

DEFAULT_TOKEN = "legacycam-smoke-test-token"


def jpeg_frame(color):
    image = BytesIO()
    Image.new("RGB", (352, 288), color).save(image, "JPEG")
    return image.getvalue()


def part(content_type, content):
    return (
        f"--frame\r\nContent-Type: {content_type}\r\nContent-Length: {len(content)}\r\n\r\n".encode()
        + content + b"\r\n"
    )


async def respond(writer, status, body=b""):
    writer.write(
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
    )
    await writer.drain()


class SimulatedCamera:
    def __init__(self, token=DEFAULT_TOKEN, *, motion=False):
        self.authorization = f"Bearer {token}".encode()
        self.jpeg = jpeg_frame("red")
        self.illuminated_jpeg = None
        self._motion_jpeg = jpeg_frame("black") if motion else None
        self._started_at = time.monotonic()
        self.active = set()
        self.flash = False
        self.flash_commands = []
        self.requests = []
        self.max_streams = 0

    async def handle(self, reader, writer):
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            request_line, *header_lines = request[:-4].split(b"\r\n")
            method, path, _ = request_line.split()
            headers = dict(line.split(b":", 1) for line in header_lines)
            headers = {name.lower(): value.strip() for name, value in headers.items()}
            self.requests.append(path)
            if headers.get(b"authorization") != self.authorization:
                await respond(writer, "401 Unauthorized")
                return
            if method != b"GET":
                await respond(writer, "405 Method Not Allowed")
                return
            if path == b"/ping":
                await respond(writer, "200 OK", b'{"ok":true}')
                return
            if path != b"/stream":
                await respond(writer, "404 Not Found")
                return
            if headers.get(b"upgrade", b"").lower() != b"legacycam/1":
                await respond(writer, "426 Upgrade Required")
                return

            self.active.add(writer)
            self.max_streams = max(self.max_streams, len(self.active))
            writer.write(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: legacycam/1\r\n\r\n")
            next_status_at = 0
            while True:
                now = time.monotonic()
                if now >= next_status_at:
                    self._send_status(writer)
                    next_status_at = now + 5
                jpeg = self.jpeg
                if self.flash and self.illuminated_jpeg:
                    jpeg = self.illuminated_jpeg
                elif self._motion_jpeg and int((now - self._started_at) / 8) % 2:
                    jpeg = self._motion_jpeg
                writer.write(part("image/jpeg", jpeg))
                await writer.drain()
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=0.2)
                except asyncio.TimeoutError:
                    continue
                if line not in (b"flash 0\n", b"flash 1\n"):
                    return
                self.flash = line == b"flash 1\n"
                self.flash_commands.append(self.flash)
                self._send_status(writer, flash_result=True)
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            return
        finally:
            self.active.discard(writer)
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    def _send_status(self, writer, flash_result=False):
        status = {
            "camera_running": True,
            "flash": self.flash,
            "flash_available": True,
            "version": "1.1.1",
        }
        if flash_result:
            status["flash_result"] = True
        writer.write(part("application/json", json.dumps(status).encode()))

    def disconnect(self):
        for writer in self.active:
            writer.close()


async def serve(args):
    camera = SimulatedCamera(args.token, motion=args.motion)
    camera.illuminated_jpeg = jpeg_frame("white")
    server = await asyncio.start_server(camera.handle, args.host, args.port)
    async with server:
        address, port = server.sockets[0].getsockname()[:2]
        print(f"Simulated LegacyCam listening on {address}, port {port}", flush=True)
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Listen address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Listen port (default: 8080 for Home Assistant)")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="Access token (default: %(default)s)")
    parser.add_argument("--motion", action="store_true", help="Alternate between two scenes every 8 seconds")
    try:
        asyncio.run(serve(parser.parse_args()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
