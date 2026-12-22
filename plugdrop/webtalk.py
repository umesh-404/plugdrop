"""Just enough HTTP to talk to the screen helper on this same PC."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator


def login(password: str) -> str:
    return "Basic " + base64.b64encode(f"plugdrop:{password}".encode()).decode()


async def send(writer: asyncio.StreamWriter, port: int, password: str, method: str, path: str, body: bytes = b"", keep: bool = False) -> None:
    writer.write(f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: {login(password)}\r\n"
                 f"Content-Length: {len(body)}\r\nConnection: {'keep-alive' if keep else 'close'}\r\n\r\n".encode() + body)
    await writer.drain()


async def receive(reader: asyncio.StreamReader) -> tuple[int, dict[str, str]]:
    """The status and the headers of an answer."""
    first = await reader.readline()
    if not first:
        raise ConnectionError("The screen helper has gone.")
    headers = {}
    while (line := await reader.readline()).strip():
        name, _, value = line.decode("latin-1").partition(":")
        headers[name.strip().lower()] = value.strip()
    return int(first.split()[1]), headers


async def content(reader: asyncio.StreamReader, headers: dict[str, str]) -> AsyncIterator[bytes]:
    if "chunked" in headers.get("transfer-encoding", "").lower():
        while size := int((await reader.readline()).split(b";")[0] or b"0", 16):
            yield await reader.readexactly(size)
            await reader.readexactly(2)
    elif "content-length" in headers:
        yield await reader.readexactly(int(headers["content-length"]))
    else:
        while data := await reader.read(1 << 16):
            yield data


async def request(port: int, password: str, method: str, path: str, body: bytes = b"") -> tuple[int, str, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        await send(writer, port, password, method, path, body)
        status, headers = await receive(reader)
        return status, headers.get("content-type", "text/plain"), b"".join([part async for part in content(reader, headers)])
    finally:
        writer.close()


async def stream(port: int, password: str, path: str) -> AsyncIterator[bytes]:
    """An endless answer, piece by piece. Raises ConnectionError if it isn't there (yet)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=1 << 22)
    try:
        await send(writer, port, password, "GET", path)
        status, headers = await receive(reader)
        if status != 200:
            raise ConnectionError(f"The screen helper answered {status}.")
        async for part in content(reader, headers):
            yield part
    except asyncio.IncompleteReadError:
        return
    finally:
        writer.close()


async def messages(parts: AsyncIterator[bytes]) -> AsyncIterator[tuple[int, bytes]]:
    """The screen's messages: a length, a kind, and the content."""
    buffer = bytearray()
    async for part in parts:
        buffer += part
        while len(buffer) >= 4 and len(buffer) >= 4 + (size := int.from_bytes(buffer[:4], "big")):
            yield buffer[4], bytes(buffer[5:4 + size])
            del buffer[:4 + size]


def message(kind: int, data: bytes) -> bytes:
    return (len(data) + 1).to_bytes(4, "big") + bytes([kind]) + data
