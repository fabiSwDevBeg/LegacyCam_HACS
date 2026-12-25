"""Camera addresses, credentials and shared entity metadata."""

import asyncio
import contextlib
import re
import socket

import voluptuous as vol

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_IP,
    CONF_SOURCE_CAMERA,
    CONF_TUYA_ENTRY,
    DEFAULT_PORT,
    DEFAULT_TIMEOUT,
    DOMAIN,
    MANUFACTURER,
    MODEL,
)


def validate_address(value):
    """Normalise an IPv4 address or LAN hostname."""
    address = value.strip().lower().rstrip(".")
    if len(address) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in address.split(".")
    ):
        raise vol.Invalid("Enter an IPv4 address or hostname")
    return address


def validate_token(value):
    if value and not re.fullmatch(r"[A-Za-z0-9._~-]{16,128}", value):
        raise vol.Invalid("Enter a token of 16–128 allowed characters")
    return value


def configured_ip(entry):
    return entry.options.get(CONF_IP, entry.data.get(CONF_IP, ""))


def entity_key(entry):
    return entry.data.get("entity_key") or entry.data[CONF_IP]


def configured_token(entry):
    return entry.options.get(CONF_ACCESS_TOKEN, entry.data.get(CONF_ACCESS_TOKEN, ""))


async def open_camera(ip, token, path, *, upgrade=False):
    """Send an HTTP request to the camera's IPv4 service."""
    try:
        ip = validate_address(ip)
        token = validate_token(token)
    except vol.Invalid as err:
        raise ValueError(str(err)) from err
    reader, writer = await asyncio.open_connection(ip, DEFAULT_PORT, family=socket.AF_INET, limit=8192)
    try:
        connection = (
            "Connection: Upgrade\r\nUpgrade: legacycam/1\r\nX-LegacyCam-Audio: pcm"
            if upgrade else "Connection: close"
        )
        auth = f"Authorization: Bearer {token}\r\n" if token else ""
        writer.write(
            f"GET {path} HTTP/1.1\r\nHost: {ip}:{DEFAULT_PORT}\r\n{connection}\r\n{auth}\r\n".encode("ascii")
        )
        await writer.drain()
    except BaseException:
        writer.close()
        raise
    return reader, writer


async def test_camera(ip, token):
    """Probe a camera during setup, before starting its stream."""
    writer = None
    try:
        async with asyncio.timeout(DEFAULT_TIMEOUT):
            reader, writer = await open_camera(ip, token, "/ping")
            status = (await reader.readline()).split(maxsplit=2)
            if len(status) > 1:
                if status[1] == b"200":
                    return None
                if status[1] == b"401":
                    return "invalid_auth"
    except (OSError, ValueError, TimeoutError):
        pass
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
    return "cannot_connect"


def device_info(entry, name):
    model = "Home Assistant Camera" if CONF_SOURCE_CAMERA in entry.data else MODEL
    if CONF_TUYA_ENTRY in entry.data:
        model = "Tuya Local Camera"
    return {
        "identifiers": {(DOMAIN, entity_key(entry))},
        "manufacturer": MANUFACTURER,
        "model": model,
        "name": name,
    }
