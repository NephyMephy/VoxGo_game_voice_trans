"""Authenticated WebSocket transport for VoxGo desktop clients."""

import asyncio
import hmac
import ipaddress
import json
import math
import queue
import re
import struct
import threading
import time
import uuid
from typing import Callable
from urllib.parse import urlparse

import aiohttp
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from loguru import logger


PROTOCOL_VERSION = 1
MAX_CONTROL_BYTES = 16 * 1024
MAX_AUDIO_BYTES = 512 * 1024
MAX_AUDIO_FRAME_BYTES = MAX_AUDIO_BYTES + MAX_CONTROL_BYTES + 4
MAX_CLIENT_OUTBOX = 32


def _websocket_url(host: str, port: int) -> str:
    host = str(host or "").strip().strip("[]")
    if not host or any(char.isspace() or char in "/?#@" for char in host):
        raise ValueError("Invalid server hostname or IP address")
    try:
        address = ipaddress.ip_address(host)
        if address.version == 6:
            host = f"[{host}]"
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host):
            raise ValueError("Invalid server hostname or IP address")
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("Server port must be between 1 and 65535")
    return f"ws://{host}:{port}/ws"


def encode_audio_frame(segment, sequence: int, window_id: str) -> bytes:
    audio = bytes(getattr(segment, "audio_data", b"") or b"")
    if not audio or len(audio) > MAX_AUDIO_BYTES or len(audio) % 2:
        raise ValueError("Audio frame must contain bounded 16-bit PCM data")
    header = {
        "protocol": PROTOCOL_VERSION,
        "sequence": int(sequence),
        "window_id": str(window_id)[:96],
        "partial": bool(getattr(segment, "partial", False)),
        "sample_rate": int(getattr(segment, "sample_rate", 0)),
        "duration_seconds": float(getattr(segment, "duration_seconds", 0.0)),
        "voice_duration_seconds": float(getattr(segment, "voice_duration_seconds", 0.0)),
        "block_count": int(getattr(segment, "block_count", 0)),
        "voice_blocks": int(getattr(segment, "voice_blocks", 0)),
        "peak_rms_dbfs": float(getattr(segment, "peak_rms_dbfs", -120.0)),
        "energy_threshold_dbfs": float(getattr(segment, "energy_threshold_dbfs", -120.0)),
        "noise_floor_dbfs": getattr(segment, "noise_floor_dbfs", None),
        "reason": str(getattr(segment, "reason", ""))[:128],
        "vad_voice_blocks": int(getattr(segment, "vad_voice_blocks", 0)),
        "energy_voice_blocks": int(getattr(segment, "energy_voice_blocks", 0)),
        "vad_confidence": float(getattr(segment, "vad_confidence", 0.0)),
        "activity_source": str(getattr(segment, "activity_source", ""))[:64],
        "latency_mode": str(getattr(segment, "latency_mode", ""))[:32],
        "voice_end_monotonic": 0.0,
        "confirmed_silence_seconds": float(getattr(segment, "confirmed_silence_seconds", 0.0)),
    }
    if not 8000 <= header["sample_rate"] <= 96000:
        raise ValueError("Unsupported audio sample rate")
    encoded_header = json.dumps(header, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded_header) > MAX_CONTROL_BYTES:
        raise ValueError("Audio frame metadata exceeds the size limit")
    return struct.pack("!I", len(encoded_header)) + encoded_header + audio


def decode_audio_frame(payload: bytes, window_cache: dict):
    from voxgo.audio.capture import SpeechSegment

    if not isinstance(payload, bytes) or len(payload) < 6 or len(payload) > MAX_AUDIO_FRAME_BYTES:
        raise ValueError("Invalid audio frame size")
    header_size = struct.unpack("!I", payload[:4])[0]
    if not 1 <= header_size <= MAX_CONTROL_BYTES or 4 + header_size >= len(payload):
        raise ValueError("Invalid audio frame header size")
    header = json.loads(payload[4:4 + header_size].decode("utf-8"))
    if not isinstance(header, dict) or header.get("protocol") != PROTOCOL_VERSION:
        raise ValueError("Unsupported audio protocol")
    sequence = header.get("sequence")
    sample_rate = header.get("sample_rate")
    window_id = header.get("window_id")
    if (isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0
            or isinstance(sample_rate, bool) or not isinstance(sample_rate, int)
            or not 8000 <= sample_rate <= 96000
            or not isinstance(window_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", window_id)):
        raise ValueError("Invalid audio frame metadata")
    if not isinstance(header.get("partial"), bool):
        raise ValueError("Invalid partial-frame flag")
    for name in ("duration_seconds", "voice_duration_seconds", "peak_rms_dbfs",
                 "energy_threshold_dbfs", "vad_confidence", "confirmed_silence_seconds"):
        value = header.get(name, 0.0)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or abs(value) > 10000 or not math.isfinite(value)):
            raise ValueError("Invalid numeric audio metadata")
    for name in ("block_count", "voice_blocks", "vad_voice_blocks", "energy_voice_blocks"):
        value = header.get(name, 0)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100000:
            raise ValueError("Invalid audio block metadata")
    noise_floor = header.get("noise_floor_dbfs")
    if noise_floor is not None and (
        isinstance(noise_floor, bool) or not isinstance(noise_floor, (int, float))
        or abs(noise_floor) > 10000 or not math.isfinite(noise_floor)
    ):
        raise ValueError("Invalid noise floor metadata")
    audio = payload[4 + header_size:]
    if not audio or len(audio) > MAX_AUDIO_BYTES or len(audio) % 2:
        raise ValueError("Invalid PCM payload")
    window = window_cache.get(window_id)
    if window is None:
        window = object()
        window_cache[window_id] = window
    elif len(window_cache) > 64:
        window_cache.pop(next(iter(window_cache)))
    if not header.get("partial"):
        window_cache.pop(window_id, None)
    return sequence, SpeechSegment(
        audio_data=audio,
        sample_rate=sample_rate,
        duration_seconds=float(header.get("duration_seconds", 0.0)),
        voice_duration_seconds=float(header.get("voice_duration_seconds", 0.0)),
        block_count=int(header.get("block_count", 0)),
        voice_blocks=int(header.get("voice_blocks", 0)),
        peak_rms_dbfs=float(header.get("peak_rms_dbfs", -120.0)),
        energy_threshold_dbfs=float(header.get("energy_threshold_dbfs", -120.0)),
        noise_floor_dbfs=header.get("noise_floor_dbfs"),
        reason=str(header.get("reason", ""))[:128],
        vad_voice_blocks=int(header.get("vad_voice_blocks", 0)),
        energy_voice_blocks=int(header.get("energy_voice_blocks", 0)),
        vad_confidence=float(header.get("vad_confidence", 0.0)),
        activity_source=str(header.get("activity_source", ""))[:64],
        latency_mode=str(header.get("latency_mode", ""))[:32],
        confirmed_silence_seconds=float(header.get("confirmed_silence_seconds", 0.0)),
        window=window,
        partial=bool(header.get("partial", False)),
    )


class DistributedServer:
    def __init__(
        self,
        bind_host: str,
        port: int,
        token: str,
        max_clients: int = 4,
        on_audio: Callable = None,
        on_control: Callable = None,
    ):
        self.bind_host = str(bind_host or "127.0.0.1")
        self.port = int(port)
        self.token = str(token or "")
        self.max_clients = max(1, min(64, int(max_clients)))
        self.on_audio = on_audio
        self.on_control = on_control
        self.session_id = uuid.uuid4().hex
        self._connections = {}
        self._sequence = 0
        self._sequence_lock = threading.Lock()
        self.app = FastAPI(title="VoxGo Distributed Server", openapi_url=None)
        self.app.websocket("/ws")(self._websocket_endpoint)

    async def _websocket_endpoint(self, websocket: WebSocket):
        await websocket.accept()
        if not self.token:
            await websocket.close(code=1011, reason="Server authentication is not configured")
            return
        try:
            message = await asyncio.wait_for(websocket.receive(), timeout=5)
            if message.get("type") != "websocket.receive" or not message.get("text"):
                await websocket.close(code=4403)
                return
            auth = json.loads(message["text"])
            supplied = auth.get("token") if isinstance(auth, dict) else None
            if (not isinstance(supplied, str) or len(supplied) > 256
                    or auth.get("type") != "auth"
                    or auth.get("protocol") != PROTOCOL_VERSION
                    or not hmac.compare_digest(supplied, self.token)):
                await websocket.close(code=4403)
                return
            if len(self._connections) >= self.max_clients:
                await websocket.close(code=4429, reason="Maximum client connections reached")
                return
            client_id = uuid.uuid4().hex
            outbox = asyncio.Queue(maxsize=MAX_CLIENT_OUTBOX)
            self._connections[websocket] = (client_id, outbox)
            await websocket.send_json({
                "type": "connected",
                "protocol": PROTOCOL_VERSION,
                "session_id": self.session_id,
                "client_id": client_id,
                "server_time": time.time(),
                "capabilities": ["subtitles", "audio_forwarding", "pause_resume", "language_selection"],
            })
            sender = asyncio.create_task(self._send_loop(websocket, outbox))
            window_cache = {}
            last_audio_sequence = -1
            try:
                while True:
                    message = await websocket.receive()
                    if message.get("type") == "websocket.disconnect":
                        break
                    if message.get("bytes") is not None:
                        sequence, segment = decode_audio_frame(message["bytes"], window_cache)
                        if sequence <= last_audio_sequence:
                            continue
                        last_audio_sequence = sequence
                        if self.on_audio:
                            self.on_audio(client_id, segment)
                        continue
                    text = message.get("text")
                    if text is None or len(text.encode("utf-8")) > MAX_CONTROL_BYTES:
                        await self._send_error(outbox, "invalid_message", "Message exceeds the size limit")
                        continue
                    try:
                        request = json.loads(text)
                    except (ValueError, TypeError):
                        await self._send_error(outbox, "invalid_json", "Message must be valid JSON")
                        continue
                    if not isinstance(request, dict):
                        await self._send_error(outbox, "invalid_message", "Message must be an object")
                        continue
                    if request.get("type") == "ping":
                        await self._enqueue(outbox, {
                            "type": "pong", "client_time": request.get("client_time"),
                            "server_time": time.time(),
                        })
                    elif request.get("type") == "control":
                        action = request.get("action")
                        if action not in ("pause", "resume", "set_languages"):
                            await self._send_error(outbox, "invalid_control", "Unsupported server control")
                            continue
                        if action == "set_languages":
                            source, target = request.get("source"), request.get("target")
                            if not all(isinstance(value, str) and len(value) <= 16 for value in (source, target)):
                                await self._send_error(outbox, "invalid_control", "Invalid language selection")
                                continue
                        if self.on_control:
                            self.on_control(client_id, request)
                    else:
                        await self._send_error(outbox, "unsupported_message", "Unsupported message type")
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
        except (asyncio.TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
            pass
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.info("Rejected malformed distributed client message: {}", type(exc).__name__)
            try:
                await websocket.close(code=4400)
            except (RuntimeError, OSError):
                pass
        finally:
            self._connections.pop(websocket, None)

    async def _send_loop(self, websocket, outbox):
        while True:
            message = await outbox.get()
            await websocket.send_json(message)

    async def _enqueue(self, outbox, message):
        if outbox.full():
            try:
                outbox.get_nowait()
            except asyncio.QueueEmpty:
                pass
        outbox.put_nowait(message)

    async def _send_error(self, outbox, code, message):
        await self._enqueue(outbox, {"type": "error", "code": code, "message": message})

    async def broadcast(self, message):
        for _, outbox in tuple(self._connections.values()):
            await self._enqueue(outbox, message)

    def emit_subtitle(self, kind: str, segment_id: str, original: str,
                      translated: str = "", latency_ms: float = None):
        if kind not in ("subtitle.partial", "subtitle.final"):
            return
        with self._sequence_lock:
            self._sequence += 1
            sequence = self._sequence
        self._schedule_broadcast({
            "type": kind,
            "session_id": self.session_id,
            "sequence": sequence,
            "segment_id": f"{self.session_id}:{str(segment_id)[:128]}",
            "original": str(original)[:4096],
            "translated": str(translated)[:4096],
            "server_time": time.time(),
            "translation_latency_ms": (
                max(0.0, min(3600000.0, float(latency_ms)))
                if latency_ms is not None and math.isfinite(float(latency_ms)) else None
            ),
        })

    def emit_control_result(self, client_id: str, ok: bool, message: str = ""):
        if self._loop and self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(
                self._send_control_result(client_id, bool(ok), str(message)[:512]),
                self._loop,
            )
            future.add_done_callback(DistributedRuntime._log_future_failure)

    async def _send_control_result(self, client_id: str, ok: bool, message: str):
        response = {"type": "control.result", "client_id": client_id,
                    "ok": ok, "message": message}
        for _, (connected_client_id, outbox) in tuple(self._connections.items()):
            if connected_client_id == client_id:
                await self._enqueue(outbox, response)
                return

    def _schedule_broadcast(self, message):
        loop = getattr(self, "_loop", None)
        if loop and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self.broadcast(message), loop)
            future.add_done_callback(DistributedRuntime._log_future_failure)


class DistributedClient:
    def __init__(self, host: str, port: int, token: str, on_message: Callable):
        self.url = _websocket_url(host, port)
        self.token = str(token or "")
        self.on_message = on_message
        self._stop = asyncio.Event()
        self._websocket = None
        self.session_id = ""
        self._last_sequence = -1
        self._audio_sequence = 0
        self._audio_windows = {}
        self._audio_queue = queue.Queue(maxsize=4)
        self._audio_lock = threading.Lock()
        self._last_ping = 0.0
        self.latency_ms = None

    @classmethod
    async def test_connection(cls, host: str, port: int, token: str, timeout: float = 3.0):
        url = _websocket_url(host, port)
        if not token:
            return False, "Authentication token is required"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(url, timeout=timeout, max_msg_size=MAX_CONTROL_BYTES) as websocket:
                    await websocket.send_json({"type": "auth", "protocol": PROTOCOL_VERSION, "token": token})
                    message = await websocket.receive(timeout=timeout)
                    if message.type != aiohttp.WSMsgType.TEXT:
                        return False, "Server rejected the connection"
                    result = json.loads(message.data)
                    if result.get("type") != "connected":
                        return False, "Server returned an invalid handshake"
                    return True, "Connected and authenticated"
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError) as exc:
            return False, str(exc)[:256]

    async def run(self):
        if not self.token:
            self.on_message({"type": "connection.status", "connected": False,
                             "message": "Configure an authentication token in Network settings"})
            return
        delay = 0.5
        timeout = aiohttp.ClientTimeout(total=None, connect=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while not self._stop.is_set():
                connected = False
                try:
                    async with session.ws_connect(
                        self.url, heartbeat=15, max_msg_size=MAX_AUDIO_FRAME_BYTES,
                        autoping=True,
                    ) as websocket:
                        self._websocket = websocket
                        await websocket.send_json({
                            "type": "auth", "protocol": PROTOCOL_VERSION, "token": self.token,
                        })
                        response = await websocket.receive(timeout=5)
                        if response.type != aiohttp.WSMsgType.TEXT:
                            raise ConnectionError("Server did not complete authentication")
                        welcome = json.loads(response.data)
                        if welcome.get("type") != "connected" or not isinstance(welcome.get("session_id"), str):
                            raise ConnectionError("Server returned an invalid authentication response")
                        self._accept_session(welcome)
                        self.on_message(welcome)
                        self.on_message({"type": "connection.status", "connected": True})
                        connected = True
                        delay = 0.5
                        audio_sender = asyncio.create_task(self._audio_send_loop(websocket))
                        heartbeat = asyncio.create_task(self._heartbeat_loop(websocket))
                        try:
                            async for message in websocket:
                                if message.type == aiohttp.WSMsgType.TEXT:
                                    if len(message.data.encode("utf-8")) > MAX_CONTROL_BYTES:
                                        continue
                                    try:
                                        data = json.loads(message.data)
                                    except (ValueError, TypeError):
                                        continue
                                    if isinstance(data, dict):
                                        self._receive(data)
                                elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE,
                                                      aiohttp.WSMsgType.ERROR):
                                    break
                        finally:
                            audio_sender.cancel()
                            heartbeat.cancel()
                            await asyncio.gather(audio_sender, heartbeat, return_exceptions=True)
                except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError, OSError, ValueError) as exc:
                    if not self._stop.is_set():
                        self.on_message({"type": "connection.status", "connected": False,
                                         "message": str(exc)[:256]})
                    connected = False
                finally:
                    self._websocket = None
                    self._discard_audio()
                    if connected and not self._stop.is_set():
                        self.on_message({"type": "connection.status", "connected": False})
                if self._stop.is_set():
                    break
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(30.0, delay * 2)

    def _accept_session(self, welcome):
        session_id = welcome["session_id"]
        if session_id != self.session_id:
            self.session_id = session_id
            self._last_sequence = -1

    def _receive(self, message):
        if message.get("type") == "pong":
            client_time = message.get("client_time")
            if isinstance(client_time, (int, float)) and self._last_ping:
                self.latency_ms = max(0.0, (time.monotonic() - self._last_ping) * 1000)
                message["latency_ms"] = self.latency_ms
        elif message.get("type") in ("subtitle.partial", "subtitle.final"):
            if message.get("session_id") != self.session_id:
                return
            sequence = message.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= self._last_sequence:
                return
            segment_id = message.get("segment_id")
            original, translated = message.get("original"), message.get("translated", "")
            if (not isinstance(segment_id, str) or len(segment_id) > 180
                    or not isinstance(original, str) or not isinstance(translated, str)):
                return
            self._last_sequence = sequence
        self.on_message(message)

    async def _heartbeat_loop(self, websocket):
        while not self._stop.is_set() and not websocket.closed:
            await asyncio.sleep(10)
            self._last_ping = time.monotonic()
            await websocket.send_json({"type": "ping", "client_time": self._last_ping})

    async def _audio_send_loop(self, websocket):
        while not self._stop.is_set() and not websocket.closed:
            try:
                payload = self._audio_queue.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.025)
                continue
            await websocket.send_bytes(payload)

    def _discard_audio(self):
        while True:
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                return

    async def send_control(self, action: str, **values):
        if self._websocket and not self._websocket.closed:
            await self._websocket.send_json({"type": "control", "action": action, **values})

    def send_audio(self, segment):
        window = getattr(segment, "window", None)
        with self._audio_lock:
            window_id = self._audio_windows.get(id(window)) if window is not None else None
            if window is not None and not window_id:
                window_id = uuid.uuid4().hex
                self._audio_windows[id(window)] = window_id
                if len(self._audio_windows) > 64:
                    self._audio_windows.pop(next(iter(self._audio_windows)))
            if window_id is None:
                window_id = uuid.uuid4().hex
            sequence = self._audio_sequence
            self._audio_sequence += 1
        try:
            payload = encode_audio_frame(segment, sequence, window_id)
        except (ValueError, TypeError, OverflowError) as exc:
            logger.warning("Skipped invalid forwarded audio frame: {}", type(exc).__name__)
            return
        if self._websocket and not self._websocket.closed:
            try:
                self._audio_queue.put_nowait(payload)
            except queue.Full:
                try:
                    self._audio_queue.get_nowait()
                except queue.Empty:
                    pass
                self._audio_queue.put_nowait(payload)
        if window is not None and not getattr(segment, "partial", False):
            with self._audio_lock:
                self._audio_windows.pop(id(window), None)

    async def stop(self):
        self._stop.set()
        websocket = self._websocket
        if websocket and not websocket.closed:
            await websocket.close()


class DistributedRuntime:
    """Owns the network event loop without blocking Qt or the audio callback."""

    def __init__(
        self,
        mode: str,
        *,
        bind_host: str = "127.0.0.1",
        host: str = "127.0.0.1",
        port: int = 8766,
        token: str = "",
        max_clients: int = 4,
        on_message: Callable = None,
        on_audio: Callable = None,
        on_control: Callable = None,
    ):
        self.mode = mode
        self.bind_host = bind_host
        self.host = host
        self.port = int(port)
        self.token = token
        self.max_clients = max_clients
        self.on_message = on_message or (lambda message: None)
        self.on_audio = on_audio
        self.on_control = on_control
        self.server = None
        self.client = None
        self.loop = None
        self.thread = None
        self._stopping = threading.Event()
        self._startup_failed = threading.Event()

    def start(self):
        if self.mode not in ("client", "server"):
            raise ValueError("Distributed runtime requires client or server mode")
        if self.mode == "server" and len(self.token) < 16:
            raise ValueError("Server mode requires an authentication token of at least 16 characters")
        if self.mode == "client":
            _websocket_url(self.host, self.port)
        if self.thread and self.thread.is_alive():
            return
        self._stopping.clear()
        self._startup_failed.clear()
        self.thread = threading.Thread(target=self._run, name="voxgo-distributed-network", daemon=True)
        self.thread.start()

    def _run(self):
        import uvicorn

        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)
        try:
            if self.mode == "server":
                self.server = DistributedServer(
                    self.bind_host, self.port, self.token, self.max_clients,
                    self.on_audio, self.on_control,
                )
                self.server._loop = loop
                config = uvicorn.Config(
                    self.server.app, host=self.bind_host, port=self.port, log_level="warning",
                    log_config=None, access_log=False, ws_max_size=MAX_AUDIO_FRAME_BYTES,
                    ws_max_queue=8,
                )
                server = uvicorn.Server(config)
                self._uvicorn_server = server
                loop.run_until_complete(server.serve())
            else:
                self.client = DistributedClient(self.host, self.port, self.token, self.on_message)
                loop.run_until_complete(self.client.run())
        except (OSError, RuntimeError, ValueError) as exc:
            self._startup_failed.set()
            self.on_message({"type": "connection.status", "connected": False,
                             "message": str(exc)[:256]})
            logger.warning("Distributed network service stopped: {}", type(exc).__name__)
        finally:
            try:
                loop.close()
            except RuntimeError:
                logger.warning("Could not close the distributed network event loop")

    def wait_until_ready(self, timeout: float = 5.0) -> bool:
        if self.mode != "server":
            return bool(self.thread and self.thread.is_alive())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            server = getattr(self, "_uvicorn_server", None)
            if server and server.started:
                return True
            if self._startup_failed.is_set() or not (self.thread and self.thread.is_alive()):
                return False
            time.sleep(0.05)
        return False

    def emit_subtitle(self, kind: str, segment_id: str, original: str, translated: str = ""):
        if self.server:
            self.server.emit_subtitle(kind, segment_id, original, translated)

    def send_audio(self, segment):
        if self.client:
            self.client.send_audio(segment)

    def send_control(self, action: str, **values):
        client, loop = self.client, self.loop
        if client and loop and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(client.send_control(action, **values), loop)
            future.add_done_callback(self._log_future_failure)

    def stop(self, timeout: float = 5.0) -> bool:
        if not self.thread:
            return True
        loop = self.loop
        if loop and loop.is_running():
            if self.mode == "server":
                server = getattr(self, "_uvicorn_server", None)
                if server:
                    server.should_exit = True
            elif self.client:
                future = asyncio.run_coroutine_threadsafe(self.client.stop(), loop)
                try:
                    future.result(timeout=2)
                except (asyncio.TimeoutError, RuntimeError):
                    logger.warning("Timed out stopping the distributed client")
        self.thread.join(timeout=max(0.1, timeout))
        return not self.thread.is_alive()

    @staticmethod
    def _log_future_failure(future):
        try:
            future.result()
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, OSError) as exc:
            logger.warning("Distributed network operation failed: {}", type(exc).__name__)


def server_url(host: str, port: int, secure: bool = False) -> str:
    """Return a validated ws/wss URL for the settings connection test."""
    url = _websocket_url(host, port)
    parsed = urlparse(url)
    scheme = "wss" if secure else "ws"
    return parsed._replace(scheme=scheme).geturl()
