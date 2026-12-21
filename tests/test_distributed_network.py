import asyncio
import queue
import socket
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path

from voxgo.app import VoxGoApp
from voxgo.audio.capture import SpeechSegment
from voxgo.config.loader import default_app_config, load_config, save_user_settings, serialize_user_settings
from voxgo.config.schema import normalize_network_settings
from voxgo.config.secrets import protect_secret, unprotect_secret
from voxgo.distributed import DistributedClient, DistributedRuntime, _websocket_url


AUTH_TOKEN = "this-is-a-test-token-with-sufficient-length"


def unused_local_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class DistributedNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.port = unused_local_port()
        self.audio_frames = queue.Queue()
        self.controls = queue.Queue()
        self.messages = []
        self.server = self._make_server()
        self.server.start()
        self.assertTrue(await asyncio.to_thread(self.server.wait_until_ready, 5))
        self.client = DistributedClient(
            "127.0.0.1", self.port, AUTH_TOKEN, self.messages.append,
        )
        self.client_task = asyncio.create_task(self.client.run())
        await self._wait_for(lambda: any(message.get("type") == "connected" for message in self.messages))

    async def asyncTearDown(self):
        if self.client:
            await self.client.stop()
        if self.client_task:
            try:
                await asyncio.wait_for(self.client_task, 3)
            except asyncio.TimeoutError:
                self.client_task.cancel()
                await asyncio.gather(self.client_task, return_exceptions=True)
        if self.server:
            await asyncio.to_thread(self.server.stop)

    def _make_server(self):
        return DistributedRuntime(
            "server", bind_host="127.0.0.1", port=self.port, token=AUTH_TOKEN,
            max_clients=2,
            on_audio=lambda client_id, segment: self.audio_frames.put((client_id, segment)),
            on_control=lambda client_id, message: self.controls.put((client_id, message)),
        )

    async def _wait_for(self, predicate, timeout=4):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.02)
        self.fail("Timed out waiting for distributed network event")

    async def test_authentication_and_server_control(self):
        ok, message = await DistributedClient.test_connection(
            "127.0.0.1", self.port, AUTH_TOKEN,
        )
        self.assertTrue(ok, message)
        ok, _ = await DistributedClient.test_connection(
            "127.0.0.1", self.port, "incorrect-token",
        )
        self.assertFalse(ok)

        await self.client.send_control("pause")
        _, request = await asyncio.to_thread(self.controls.get, True, 2)
        self.assertEqual(request["action"], "pause")

    async def test_audio_frames_are_binary_bounded_pcm(self):
        window = object()
        partial = SpeechSegment(
            audio_data=b"\x01\x00" * 800, sample_rate=16000, duration_seconds=0.1,
            voice_duration_seconds=0.08, block_count=3, voice_blocks=2,
            peak_rms_dbfs=-18.0, energy_threshold_dbfs=-42.0, noise_floor_dbfs=-55.0,
            reason="checkpoint", window=window, partial=True,
        )
        final = SpeechSegment(
            audio_data=b"\x02\x00" * 1200, sample_rate=16000, duration_seconds=0.15,
            voice_duration_seconds=0.12, block_count=4, voice_blocks=3,
            peak_rms_dbfs=-17.0, energy_threshold_dbfs=-42.0, noise_floor_dbfs=-55.0,
            reason="silence", window=window, partial=False,
        )
        self.client.send_audio(partial)
        self.client.send_audio(final)
        _, received_partial = await asyncio.to_thread(self.audio_frames.get, True, 2)
        _, received_final = await asyncio.to_thread(self.audio_frames.get, True, 2)
        self.assertTrue(received_partial.partial)
        self.assertEqual(received_partial.audio_data, partial.audio_data)
        self.assertFalse(received_final.partial)
        self.assertEqual(received_final.audio_data, final.audio_data)
        self.assertIs(received_partial.window, received_final.window)

    async def test_partial_and_final_events_reuse_segment_and_reconnect(self):
        network_server = self.server.server
        segment_id = "utterance-7"
        network_server.emit_subtitle("subtitle.partial", segment_id, "original")
        network_server.emit_subtitle("subtitle.final", segment_id, "original", "translated")
        await self._wait_for(lambda: sum(
            message.get("segment_id", "").endswith(segment_id)
            for message in self.messages
        ) == 2)
        subtitles = [message for message in self.messages if message.get("segment_id", "").endswith(segment_id)]
        self.assertEqual([message["type"] for message in subtitles],
                         ["subtitle.partial", "subtitle.final"])
        self.assertEqual(subtitles[0]["segment_id"], subtitles[1]["segment_id"])
        self.assertLess(subtitles[0]["sequence"], subtitles[1]["sequence"])

        await asyncio.to_thread(self.server.stop)
        await self._wait_for(lambda: any(
            message.get("type") == "connection.status" and not message.get("connected")
            for message in self.messages
        ))
        self.server = self._make_server()
        self.server.start()
        self.assertTrue(await asyncio.to_thread(self.server.wait_until_ready, 5))
        await self._wait_for(
            lambda: sum(message.get("type") == "connected" for message in self.messages) >= 2,
            timeout=8,
        )


class DistributedConfigAndStartupTests(unittest.TestCase):
    def test_mode_normalization_and_host_validation(self):
        config = default_app_config()
        config.app.mode = "invalid"
        config.app.server_port = 90000
        config.app.max_clients = 0
        normalize_network_settings(config)
        self.assertEqual(config.app.mode, "standalone")
        self.assertEqual(config.app.server_port, 65535)
        self.assertEqual(config.app.max_clients, 1)
        with self.assertRaises(ValueError):
            _websocket_url("host/path", 8766)

    def test_network_settings_round_trip_and_token_protection(self):
        token = "this-token-must-not-be-written-as-plaintext"
        protected = protect_secret(token)
        self.assertNotIn(token, protected)
        self.assertEqual(unprotect_secret(protected), token)
        config = default_app_config()
        config.app.mode = "client"
        config.app.server_host = "192.168.1.20"
        config.app.auth_token = token
        serialized = serialize_user_settings(config)
        self.assertNotIn(token, serialized["app"]["auth_token"])
        with tempfile.TemporaryDirectory() as runtime_dir:
            self.assertTrue(save_user_settings(config, Path(runtime_dir)))
            restored = load_config(runtime_dir=Path(runtime_dir))
        self.assertEqual(restored.app.mode, "client")
        self.assertEqual(restored.app.server_host, "192.168.1.20")
        self.assertEqual(restored.app.auth_token, token)

    def test_client_backend_skips_local_inference_initialization(self):
        app = VoxGoApp.__new__(VoxGoApp)
        app.config = SimpleNamespace(app=SimpleNamespace(mode="client"))
        app._operating_mode = "client"
        app._startup_signals = SimpleNamespace(backend_ready=Mock())
        app._backend_ready = False
        app._speech_recognizer = None
        app._translation = Mock()
        with patch("voxgo.app.apply_game_friendly_thread_priority"), \
                patch("voxgo.app.SpeechRecognizer") as recognizer:
            app._initialize_backend_services()
        recognizer.assert_not_called()
        app._translation.initialize.assert_not_called()
        app._startup_signals.backend_ready.emit.assert_called_once()
        self.assertTrue(app._backend_ready)


if __name__ == "__main__":
    unittest.main()
