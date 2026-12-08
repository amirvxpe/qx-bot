import asyncio

from bot.engine import Engine
from bot.health import Health


async def test_health_no_identifying_data(settings, store):
    health = Health(Engine(settings, store, None))
    health.server = await asyncio.start_server(health.handle, "127.0.0.1", 0)
    port = health.server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /health HTTP/1.1\r\n\r\n")
        await writer.drain()
        response = await reader.read()
        assert b"503 Service Unavailable" in response
        assert b"12345" not in response and b"token" not in response
        writer.close()
        await writer.wait_closed()
        health.ready = True
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /health HTTP/1.1\r\n\r\n")
        await writer.drain()
        assert b"200 OK" in await reader.read()
        writer.close()
        await writer.wait_closed()
    finally:
        await health.stop()
