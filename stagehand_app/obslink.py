"""The connection to OBS through its own websocket (Tools > WebSocket Server Settings), on a thread with an asyncio loop.
It connects again by itself when OBS was closed. Everything that talks to OBS runs on that loop (`run` from elsewhere)."""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Awaitable, Callable

import simpleobsws

URL = "ws://127.0.0.1:4455"
AGAIN_S = 1.5
# scenes, inputs, transitions, filters, outputs, scene items, UI, general, config: not the many-a-second ones
EVENTS = sum(1 << n for n in (0, 1, 2, 3, 4, 5, 6, 7, 10))


class ObsError(Exception):
    pass


class ObsLink:
    def __init__(self, on_event: Callable[[str, dict], Awaitable], on_up: Callable[[], Awaitable], on_down: Callable[[], None],
                 password: str = "", say: Callable[[str], None] = print, url: str = URL):
        self.on_event, self.on_up, self.on_down, self.password, self.say, self.url = on_event, on_up, on_down, password, say, url
        self.up = False
        self.why = "OBS is not running, or its websocket is off."
        self.needs_password = False
        self._ws: simpleobsws.WebSocketClient | None = None
        self._events: asyncio.Queue | None = None
        self.loop = asyncio.new_event_loop()
        self._closed = False
        threading.Thread(target=self._thread, daemon=True, name="obs").start()

    def _thread(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._keeper = self.loop.create_task(self._keep())
        self.loop.run_forever()

    def run(self, coro, timeout: float = 10.0):
        """From another thread: run this on the loop and wait for it."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def call(self, what: str, **data) -> dict:
        """One request; its answer. Raises ObsError when OBS refuses or is gone."""
        ws = self._ws
        if ws is None or not ws.identified:
            raise ObsError("OBS is not connected.")
        try:
            r = await ws.call(simpleobsws.Request(what, data or None), timeout=5)
        except Exception as e:  # noqa: BLE001 - closed meanwhile, no answer: the caller goes on without
            raise ObsError(f"{what}: {type(e).__name__}") from e
        if not r.ok():
            raise ObsError(f"{what}: {r.requestStatus.comment or r.requestStatus.code}")
        return r.responseData or {}

    async def tell(self, what: str, **data) -> None:
        """One request without waiting for the answer (a fade's steps)."""
        ws = self._ws
        if ws is not None and ws.identified:
            try:
                await ws.emit(simpleobsws.Request(what, data))
            except Exception:  # noqa: BLE001 - gone: _keep sees it
                pass

    async def _keep(self) -> None:
        while not self._closed:
            ws = simpleobsws.WebSocketClient(url=self.url, password=self.password, identification_parameters=
                                             simpleobsws.IdentificationParameters(eventSubscriptions=EVENTS))
            feeder = None
            try:
                await asyncio.wait_for(ws.connect(), 3)
                if not await ws.wait_until_identified(3):
                    self.needs_password = bool(ws.hello_message and "authentication" in ws.hello_message)
                    self.why = "OBS asks for its websocket password." if self.needs_password else "OBS did not answer."
                    raise ConnectionError
                self._events = q = asyncio.Queue()

                async def take(kind, data):
                    q.put_nowait((kind, data or {}))
                ws.register_event_callback(take)
                self._ws, self.up, self.needs_password, self.why = ws, True, False, ""
                self.say("connected to OBS")
                feeder = asyncio.create_task(self._feed(q))
                while ws.recv_task is not None and not ws.recv_task.done():     # it ends when OBS closes the connection
                    await asyncio.sleep(0.2)
            except Exception:  # noqa: BLE001 - not there: again soon
                if not self.needs_password:
                    self.why = "OBS is not running, or its websocket is off."
            if feeder is not None:
                feeder.cancel()
            was, self.up, self._ws = self.up, False, None
            if was:
                self.say("OBS is gone")
                self.on_down()
            try:
                await ws.disconnect()
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(AGAIN_S)

    async def _feed(self, q: asyncio.Queue) -> None:
        """What happens in OBS, one after the other and in order."""
        await self._safely(self.on_up())
        while True:
            kind, data = await q.get()
            await self._safely(self.on_event(kind, data))

    async def _safely(self, coro) -> None:
        try:
            await coro
        except ObsError as e:
            self.say(f"OBS: {e}")
        except Exception as e:  # noqa: BLE001 - one bad event must not end the connection
            self.say(f"OBS: {type(e).__name__}: {e}")

    def reconnect(self, password: str) -> None:
        self.password = password

    def close(self) -> None:
        self._closed = True
        self.loop.call_soon_threadsafe(self.loop.stop)
        time.sleep(0.05)
