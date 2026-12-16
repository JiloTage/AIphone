import io
import asyncio
import json
import tempfile
import unittest
import wave
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from backend.server import create_app, speech_payload
from backend.reference import prepare
from backend.settings import VoiceSettings, validate_options, validate_recording
from test_voice import VOICE, INSTRUCTIONS, PCMStream

AUTH = {"Authorization": "Bearer internal-secret"}


def recording(seconds=0.5):
    out = io.BytesIO()
    with wave.open(out, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes(b"\x01\x00" * int(seconds * 24000))
    return out.getvalue()


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.requests = []
        self.commits = 0

        async def upstream(request):
            if request.url.path == "/health":
                return httpx.Response(200)
            self.requests.append(request)
            if request.url.path == "/speech/voices":
                return httpx.Response(200, json={"held": {}})
            return httpx.Response(200, headers={"x-sample-rate": "48000"}, stream=PCMStream())

        def commit():
            self.commits += 1

        self.app = create_app("internal-secret", VOICE, INSTRUCTIONS, httpx.MockTransport(upstream), self.directory.name, commit)

    def state(self, client):
        response = client.get("/settings", headers=AUTH)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def upload(self, client, revision, name="声の検証"):
        return client.post("/references", params={"name": name}, headers={**AUTH, "If-Match": revision, "Content-Type": "audio/wav"}, content=recording())

    def test_settings_validation_and_payload_do_not_accept_model_or_voice_injection(self):
        for options in [{"model": "other"}, {"voice": "someone"}, {"response_format": "wav"}, {"steps": True}, {"steps": 65}, {"steps": 1.5}, {"speed": float("nan")}, {"seed": -1}, {"seconds": 31}, {"language": "en"}, {"keep_tail": 1}, {"tail_std_threshold": 0}, {"instructions": "a" * 1001}, {"seconds": 3, "duration_scale": 2}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)
        data = speech_payload("もしもし。", VOICE, INSTRUCTIONS, {"seed": None, "seconds": 3, "duration_scale": 1, "keep_tail": True, "tail_window_size": 30, "instructions": "ゆっくり"})
        self.assertNotIn("seed", data)
        self.assertNotIn("duration_scale", data)
        self.assertNotIn("tail_window_size", data)
        self.assertEqual(data["instructions"], "ゆっくり")

    def test_recording_validation_checks_format_duration_and_truncation(self):
        self.assertEqual(validate_recording(recording()), 0.5)
        for data in [b"not audio", recording(0.1), recording(121), recording()[:-2]]:
            with self.assertRaises(ValueError):
                validate_recording(data)
        invalid = bytearray(recording())
        invalid[22] = 2
        with self.assertRaises(ValueError):
            validate_recording(invalid)

    def test_persistence_across_instances_conflicts_and_deletion(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/settings").status_code, 401)
            initial = self.state(client)
            response = self.upload(client, initial["revision"])
            self.assertEqual(response.status_code, 200)
            state = response.json()
            reference_id = state["references"][0]["id"]
            changed = {"options": {"speed": 1.25, "seed": None}, "reference_id": reference_id}
            stale = client.put("/settings", headers={**AUTH, "If-Match": initial["revision"]}, json=changed)
            self.assertEqual(stale.status_code, 409)
            saved = client.put("/settings", headers={**AUTH, "If-Match": state["revision"]}, json=changed)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(self.commits, 2)
            recovered = VoiceSettings(self.directory.name, VOICE, INSTRUCTIONS).read()
            self.assertEqual(recovered["options"]["speed"], 1.25)
            self.assertIsNone(recovered["options"]["seed"])
            self.assertEqual(recovered["reference_id"], reference_id)
            self.assertEqual(client.get(f"/references/{reference_id}", headers=AUTH).content, recording())
            deleted = client.delete(f"/references/{reference_id}", headers={**AUTH, "If-Match": recovered["revision"]})
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(deleted.json()["reference_id"], "")
            self.assertEqual(deleted.json()["references"], [])
            self.assertFalse((Path(self.directory.name) / f"{reference_id}.wav").exists())
            self.assertEqual(client.get(f"/references/{reference_id}", headers=AUTH).status_code, 400)

    def test_pdd2_reads_mf_settings_and_stages_voice_without_rewriting_volume(self):
        folder = Path(self.directory.name)
        voices = folder / "native"
        rid = "a" * 32
        (folder / (rid + ".wav")).write_bytes(recording())
        state = {"options": {"steps": 4, "speed": 1.25}, "reference_id": rid,
                 "references": [{"id": rid}], "revision": "previous"}
        saved = folder / "settings.json"
        saved.write_text(json.dumps(state))

        def encode(data):
            return b"GGUFprepared"

        encode.version = b"v5"
        chunks = [b"x" * 10304, b"y" * 10336, b"z" * 10304, b"t" * 1024]

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for chunk in chunks:
                    yield chunk

        async def handler(request):
            if request.url.path == "/health":
                return httpx.Response(200)
            self.assertEqual(request.url.path, "/v1/audio/speech")
            payload = json.loads(request.content)
            self.assertNotIn("steps", payload)
            self.assertEqual(payload["speed"], 1.25)
            self.assertEqual(payload["voice"], "saved_" + rid)
            self.assertEqual((voices / ("saved_" + rid + ".gguf")).read_bytes(), b"GGUFprepared")
            return httpx.Response(200, stream=Stream())

        app = create_app("internal-secret", VOICE, INSTRUCTIONS, httpx.MockTransport(handler),
                         folder, encoder=encode, voice_dir=voices)
        with TestClient(app) as client, client.websocket_connect("/ws", headers=AUTH) as ws:
            self.assertEqual(self.state(client)["options"]["steps"], 2)
            self.assertEqual(ws.receive_json()["type"], "ready")
            ws.send_json({"type": "speak", "id": "1", "text": "はい。わかりました。"})
            self.assertEqual(ws.receive_json()["type"], "audio.start")
            self.assertEqual(ws.receive_bytes(), b"".join(chunks[:3]))
            self.assertEqual(ws.receive_bytes(), chunks[3])
            self.assertEqual(ws.receive_json()["type"], "audio.done")
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), state)
        with TestClient(app) as client:
            updated = client.put("/settings", headers={**AUTH, "If-Match": "previous"},
                                 json={"options": {"speed": 1.1, "steps": 2}, "reference_id": rid}).json()
            self.assertEqual(updated["options"]["steps"], 2)
            self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["options"]["steps"], 4)
            client.delete("/references/" + rid, headers={**AUTH, "If-Match": updated["revision"]}).raise_for_status()
            self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["options"]["steps"], 4)

    def test_saved_options_and_reference_reach_native_speech_and_are_cached(self):
        with TestClient(self.app) as client:
            state = self.upload(client, self.state(client)["revision"]).json()
            reference_id = state["references"][0]["id"]
            state = client.put("/settings", headers={**AUTH, "If-Match": state["revision"]}, json={"options": {"speed": 1.3, "steps": 6, "instructions": "優しい声"}, "reference_id": reference_id}).json()
            with client.websocket_connect("/ws", headers=AUTH) as ws:
                ws.receive_json()
                for item in ("first", "second"):
                    if item == "second":
                        removed = client.delete(f"/references/{reference_id}", headers={**AUTH, "If-Match": state["revision"]})
                        self.assertEqual(removed.status_code, 200)
                    ws.send_json({"type": "speak", "id": item, "text": "こんにちは。"})
                    self.assertEqual(ws.receive_json()["type"], "audio.start")
                    self.assertEqual(len(ws.receive_bytes() + ws.receive_bytes()), 6)
                    self.assertEqual(ws.receive_json()["type"], "audio.done")
            self.assertEqual([r.url.path for r in self.requests], ["/speech/voices", "/v1/audio/speech", "/v1/audio/speech"])
            self.assertIn(recording(), self.requests[0].content)
            payload = json.loads(self.requests[1].content)
            self.assertEqual(payload["voice"], f"saved_{reference_id}")
            self.assertEqual(payload["speed"], 1.3)
            self.assertNotIn("steps", payload)
            self.assertEqual(state["options"]["steps"], 2)
            self.assertEqual(payload["instructions"], "優しい声")
            self.assertEqual(json.loads(self.requests[2].content)["voice"], f"saved_{reference_id}")

    def test_bad_settings_do_not_call_upstream_or_overwrite_storage(self):
        with TestClient(self.app) as client:
            state = self.state(client)
            for body in [None, [], {"options": {"steps": 0}, "reference_id": ""}, {"options": {}, "reference_id": "../../secret"}]:
                response = client.put("/settings", headers={**AUTH, "If-Match": state["revision"]}, json=body)
                self.assertEqual(response.status_code, 400)
            self.assertEqual(self.state(client)["revision"], state["revision"])
            with client.websocket_connect("/ws", headers=AUTH) as ws:
                ws.receive_json()
                ws.send_json({"type": "speak", "id": "invalid", "text": "こんにちは。", "options": {"voice": "saved_other"}})
                self.assertEqual(ws.receive_json()["type"], "error")
                ws.send_json({"type": "ping"})
                self.assertEqual(ws.receive_json()["type"], "pong")
            self.assertEqual(self.requests, [])

    def test_cancelling_reference_load_does_not_register_it_twice(self):
        import threading
        started = threading.Event()
        registrations = []

        async def upstream(request):
            if request.url.path == "/health":
                return httpx.Response(200)
            if request.url.path == "/speech/voices":
                registrations.append(request)
                started.set()
                await asyncio.sleep(0.05)
                return httpx.Response(200, json={})
            return httpx.Response(200, headers={"x-sample-rate": "48000"}, stream=PCMStream())

        app = create_app("internal-secret", VOICE, INSTRUCTIONS, httpx.MockTransport(upstream), self.directory.name)
        with TestClient(app) as client:
            state = self.upload(client, self.state(client)["revision"]).json()
            reference_id = state["references"][0]["id"]
            with client.websocket_connect("/ws", headers=AUTH) as ws:
                ws.receive_json()
                ws.send_json({"type": "speak", "id": "first", "text": "こんにちは。", "reference_id": reference_id})
                self.assertTrue(started.wait(2))
                ws.send_json({"type": "cancel"})
                self.assertEqual(ws.receive_json()["type"], "audio.cancelled")
                ws.send_json({"type": "speak", "id": "next", "text": "こんにちは。", "reference_id": reference_id})
                self.assertEqual(ws.receive_json()["type"], "audio.start")
                ws.receive_bytes(); ws.receive_bytes()
                self.assertEqual(ws.receive_json()["type"], "audio.done")
            self.assertEqual(len(registrations), 1)

    def test_voice_file_survives_restart_and_is_deleted_with_the_wav(self):
        calls = []

        def encode(wav):
            calls.append(wav)
            return b"GGUFprepared"

        encode.version = b"v5"
        files = []

        async def handler(request):
            if request.url.path == "/speech/voices":
                files.append(request.content)
            if request.url.path == "/v1/audio/speech":
                return httpx.Response(200, headers={"x-sample-rate": "48000"}, stream=PCMStream())
            return httpx.Response(200)

        def instance(commit=None):
            return TestClient(create_app("internal-secret", VOICE, INSTRUCTIONS, httpx.MockTransport(handler),
                                         self.directory.name, commit=commit, encoder=encode))

        def speak(ws):
            ws.send_json({"type": "speak", "id": "test", "text": "こんにちは。"})
            self.assertEqual(ws.receive_json()["type"], "audio.start")
            ws.receive_bytes()
            ws.receive_bytes()
            self.assertEqual(ws.receive_json()["type"], "audio.done")

        with instance() as client:
            state = self.upload(client, "initial").json()
            rid = state["references"][0]["id"]
            state = client.put("/settings", headers={**AUTH, "If-Match": state["revision"]},
                               json={"options": {}, "reference_id": rid}).json()
            self.assertEqual(calls, [recording()])
        cache = Path(self.directory.name) / f"{rid}.voice"
        for i in range(4):
            if i == 1:
                cache.unlink()  # A legacy upload has only a WAV.
            if i == 2:
                cache.write_bytes(cache.read_bytes()[:-1])
            if i == 3:
                encode.version = b"next"
            with instance() as client, client.websocket_connect("/ws", headers=AUTH) as ws:
                self.assertEqual(ws.receive_json()["type"], "ready")
                speak(ws)
                speak(ws)
                self.assertEqual(len(files), i + 1)
                self.assertIn(b"GGUFprepared", files[-1])
                self.assertNotIn(recording(), files[-1])
                self.assertEqual(len(calls), i + 1)
                self.assertEqual(client.get("/references/" + rid, headers=AUTH).content, recording())
                self.assertEqual(self.state(client)["revision"], state["revision"])

        def unavailable():
            raise OSError("Volume unavailable")

        cache.unlink()
        with instance(unavailable) as client, client.websocket_connect("/ws", headers=AUTH) as ws:
            ws.receive_json()
            with self.assertLogs(level="WARNING"):
                speak(ws)
            speak(ws)
        with instance() as client, client.websocket_connect("/ws", headers=AUTH) as ws:
            ws.receive_json()
            self.assertEqual(client.delete("/references/" + rid, headers={**AUTH, "If-Match": state["revision"]}).status_code, 200)
            self.assertFalse(cache.exists())
            speak(ws)
            self.assertFalse(cache.exists())
            self.assertFalse(cache.with_suffix(".wav").exists())

    def test_failed_voice_cleanup_leaves_the_recording_available_for_retry(self):
        with TestClient(self.app) as client:
            state = self.upload(client, "initial").json()
            rid = state["references"][0]["id"]
            cache = Path(self.directory.name) / f"{rid}.voice"
            cache.mkdir()  # Unlinking this path will fail.
            url = "/references/" + rid
            headers = {**AUTH, "If-Match": state["revision"]}
            self.assertEqual(client.delete(url, headers=headers).status_code, 503)
            self.assertEqual(self.state(client), state)
            self.assertEqual(client.get(url, headers=AUTH).content, recording())
            cache.rmdir()
            self.assertEqual(client.delete(url, headers=headers).status_code, 200)

    def test_voice_cache_rejects_changed_source_and_failed_encoder(self):
        path = Path(self.directory.name) / "test.voice"
        path.with_suffix(".wav").write_bytes(recording())

        def encode(data):
            return b"GGUF" + data[:44]

        encode.version = b"v5"
        self.assertTrue(prepare(encode, path, recording())[1])
        self.assertFalse(prepare(encode, path, recording())[1])
        self.assertTrue(prepare(encode, path, recording(1))[1])

        def broken(data):
            raise OSError("encoder failure")

        broken.version = b"v6"
        with self.assertLogs(level="WARNING"):
            self.assertEqual(prepare(broken, path, recording()), (recording(), False))
        self.assertFalse(path.with_suffix(".pending").exists())


if __name__ == "__main__":
    unittest.main()
