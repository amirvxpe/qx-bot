import asyncio
import json

from bot.domain import now_utc
from bot.engine import Engine


class Health:
    def __init__(self, engine: Engine):
        self.e = engine
        self.ready = False
        self.server = None

    async def start(self):
        self.server = await asyncio.start_server(
            self.handle, self.e.s.health_host, self.e.s.port, limit=4096
        )

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=3)
            path = line.split(b" ")[1] if b" " in line else b""
            live = self.ready and all(
                (now_utc() - tick).total_seconds() < max(180, self.e.s.ai_timeout * 3)
                for tick in (
                    self.e.last_worker_tick,
                    self.e.last_sender_tick,
                    self.e.last_report_tick,
                )
            )
            status = "200 OK" if live else "503 Service Unavailable"
            if path not in (b"/health", b"/"):
                status = "404 Not Found"
            # No source names, IDs, destination, credentials or exception text on public endpoint.
            body = json.dumps(
                {"ok": live, "monitor": "ok" if self.e.monitor.healthy else "degraded"}
            ).encode()
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await asyncio.wait_for(writer.drain(), timeout=3)
        except (TimeoutError, ConnectionError, ValueError, IndexError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
