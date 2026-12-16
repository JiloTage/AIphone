import asyncio
import json
import threading
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from backend.server import DELIVERY, create_app, speech_payload

ROOT = Path(__file__).resolve().parents[1]
VOICE = json.loads((ROOT / "config/voice.json").read_text(encoding="utf-8"))
INSTRUCTIONS = (ROOT / "prompts/voice.txt").read_text(encoding="utf-8")


class PCMStream(httpx.AsyncByteStream):
    def __init__(self, stalled=False, release=None):
        self.stalled = stalled
        self.release = release

    async def __aiter__(self):
        if self.stalled:
            await asyncio.sleep(3600)
        yield b"\x00\x00\x01"
        if self.release is not None and not await asyncio.to_thread(self.release.wait, 2):
            raise httpx.ReadTimeout("First PCM sample was buffered instead of forwarded")
        yield b"\x00\x02\x00"


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.release = threading.Event()

        async def handler(request):
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "ok"})
            self.requests.append(json.loads(request.content))
            stalled = self.requests[-1]["input"] == "待機"
            release = self.release if self.requests[-1]["input"] == "ストリーム検証" else None
            return httpx.Response(200, headers={"x-sample-rate": "48000"}, stream=PCMStream(stalled, release))

        self.client = TestClient(create_app("internal-secret", VOICE, INSTRUCTIONS, httpx.MockTransport(handler)))

    def test_payload_validation(self):
        for text in [None, "", " ", "あ" * 4001]:
            with self.assertRaises(ValueError):
                speech_payload(text, VOICE, INSTRUCTIONS)
        data = speech_payload("もしもし。", VOICE, INSTRUCTIONS)
        self.assertNotIn("model", data)
        self.assertNotIn("steps", data)
        self.assertEqual(data["codec_decoder"], "w384-48k")
        self.assertEqual(data["sample_rate"], 48000)
        self.assertEqual(data["response_format"], "pcm")
        self.assertEqual(data["stream_format"], "audio")

    def test_health_is_authenticated_and_requires_speech_server(self):
        with self.client as client:
            self.assertEqual(client.get("/health").status_code, 401)
            self.assertEqual(client.get("/health", headers={"Authorization": "Bearer internal-secret"}).json(), {"status": "ready"})

    def test_unauthorized_socket(self):
        with self.client as client:
            with self.assertRaises(Exception):
                with client.websocket_connect("/ws") as ws:
                    ws.receive_json()

    def test_direct_socket_checks_speech_before_ready(self):
        async def unavailable(request):
            self.assertEqual(request.url.path, "/health")
            return httpx.Response(503)

        api = create_app("test", VOICE, INSTRUCTIONS, httpx.MockTransport(unavailable))
        with TestClient(api) as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer test"}) as ws:
            self.assertEqual(ws.receive_json()["type"], "error")
            self.assertEqual(ws.receive()["type"], "websocket.close")

    def test_pdd_opening_short_odd_and_split_threshold(self):
        part = b"ab" * 11520
        for data in [b"abcd", b"abc", part, part * 2]:
            async def handler(request):
                if request.url.path == "/health":
                    return httpx.Response(200)
                return httpx.Response(200, content=data)

            api = create_app("test", VOICE, INSTRUCTIONS, httpx.MockTransport(handler), voice_dir=Path("."))
            with TestClient(api) as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer test"}) as ws:
                self.assertEqual(ws.receive_json()["type"], "ready")
                ws.send_json({"type": "speak", "id": "1", "text": "はい。"})
                self.assertEqual(ws.receive_json()["type"], "audio.start")
                if len(data) % 2:
                    self.assertEqual(ws.receive_json()["type"], "error")
                else:
                    self.assertEqual(ws.receive_bytes(), data[:len(part)])
                    if len(data) > len(part):
                        self.assertEqual(ws.receive_bytes(), part)
                    self.assertEqual(ws.receive_json()["type"], "audio.done")

    def test_only_a_large_opening_is_split_and_samples_stay_aligned(self):
        for rate in (24000, 48000):
            with self.subTest(rate=rate):
                part = rate * 240 // 1000
                first = b"\x01\x00" * part + b"\x02\x00" * part
                rest = b"\x03\x00" * (part * 2 + 1)

                class LargeStream(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield first[:1]
                        yield first[1:] + rest[:1]
                        yield rest[1:]

                async def handler(request):
                    if request.url.path == "/health":
                        return httpx.Response(200)
                    return httpx.Response(200, headers={"x-sample-rate": str(rate)}, stream=LargeStream())

                api = create_app("test", VOICE, INSTRUCTIONS, httpx.MockTransport(handler))
                with TestClient(api) as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer test"}) as ws:
                    self.assertEqual(ws.receive_json()["type"], "ready")
                    for i in range(2):
                        ws.send_json({"type": "speak", "id": str(i), "text": "こんにちは。"})
                        self.assertEqual(ws.receive_json()["sample_rate"], rate)
                        self.assertEqual(ws.receive_bytes(), first[:part * 2])
                        self.assertEqual(ws.receive_bytes(), first[part * 2:])
                        self.assertEqual(ws.receive_bytes(), rest)
                        self.assertEqual(ws.receive_json()["type"], "audio.done")

    def test_style_error_does_not_leak_upstream_data_or_break_the_call(self):
        async def upstream(request):
            if request.url.path == "/health":
                return httpx.Response(200)
            if json.loads(request.content)["instructions"] == "あ" * 600:
                return httpx.Response(400, json={"error": {"param": "instructions", "message": "private details",
                                                            "code": "unsupported_value"}})
            return httpx.Response(200, stream=PCMStream())

        api = create_app("test", VOICE, INSTRUCTIONS, httpx.MockTransport(upstream))
        with TestClient(api) as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer test"}) as ws:
            self.assertEqual(ws.receive_json()["type"], "ready")
            ws.send_json({"type": "speak", "id": "bad", "text": "こんにちは。", "options": {"instructions": "あ" * 600}})
            error = ws.receive_json()
            self.assertEqual(error["id"], "bad")
            self.assertEqual(error["type"], "error")
            self.assertIn("話し方", error["message"])
            self.assertNotIn("private", error["message"])
            ws.send_json({"type": "speak", "id": "ok", "text": "もう一度。"})
            self.assertEqual(ws.receive_json()["type"], "audio.start")
            self.assertEqual(len(ws.receive_bytes() + ws.receive_bytes()), 6)
            self.assertEqual(ws.receive_json(), {"type": "audio.done", "id": "ok"})

    def test_call_delivery_is_limited_to_tested_tags_and_one_turn(self):
        allowed = {"gentle", "cheerful", "playful", "breathy sigh", "surprised", "serious"}
        self.assertEqual(set(DELIVERY), allowed)
        with self.client as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer internal-secret"}) as ws:
            self.assertEqual(ws.receive_json()["type"], "ready")

            def speak(text, **fields):
                ws.send_json({"type": "speak", "id": "test", "text": text, **fields})
                self.assertEqual(ws.receive_json()["type"], "audio.start")
                self.assertEqual(len(ws.receive_bytes() + ws.receive_bytes()), 6)
                self.assertEqual(ws.receive_json()["type"], "audio.done")
                return self.requests[-1]

            for cue in sorted(allowed):
                result = speak("そうなんだね。", delivery=cue)
                self.assertEqual(result["input"], f"[{cue}]そうなんだね。")
                self.assertEqual(result["instructions"], DELIVERY[cue]["instructions"])
                self.assertNotIn("steps", result)
                self.assertEqual((result["speed"], result["seed"]), (1, 42))
            cues = [[0, "[cheerful]"], [4, "<whisper>"], [7, "</whisper>"], [7, "[gentle]"]]
            result = speak("🎉ね。\n秘密。またね。", delivery=cues, options={"instructions": "低い声"})
            self.assertEqual(result["input"], "[cheerful]🎉ね。\n<whisper>秘密。</whisper>[gentle]またね。")
            self.assertEqual(result["instructions"], "低い声")
            self.assertEqual(speak("あいう", delivery=[[1, "[gentle]"]])["input"], "あ[gentle]いう")
            self.assertEqual(speak("a<b and c>dね", delivery=[[11, "[gentle]"]])["input"], "a＜b and c＞d[gentle]ね")
            for invalid in ([[0, "<soft>"]], [[0, "<soft>"], [1, "</gentle>"]], [[0, "[foo]"]],
                            [[2, "[gentle]"], [0, "[gentle]"]], [[-1, "[gentle]"]], [[True, "[gentle]"]],
                            [[0, {}]], [[0, "<script>"]], [[10, "[gentle]"]]):
                self.assertEqual(speak("大丈夫。", delivery=invalid)["input"], "大丈夫。")
            for bad in ("", "sobbing", "playful][sobbing", None, ["gentle"]):
                result = speak("もしもし。", delivery=bad)
                self.assertEqual(result["input"], "もしもし。")
                self.assertEqual(result["instructions"], INSTRUCTIONS.strip())
            result = speak("［sobbing］<whisper>テスト</whisper>", delivery="gentle", options={"instructions": "低い声"})
            self.assertEqual(result["instructions"], "低い声")
            self.assertEqual(result["input"].count("["), 1)
            self.assertNotIn("<", result["input"])
            self.assertEqual(speak("3 < 5", delivery="")["input"], "3 < 5")
            self.assertEqual(speak("x<y", delivery="")["input"], "x<y")
            ws.send_json({"type": "speak", "id": "empty", "text": "<stage-whisper></Whisper>", "delivery": "gentle"})
            self.assertEqual(ws.receive_json()["type"], "error")
            self.assertEqual(speak("大丈夫。", delivery="")["input"], "大丈夫。")
            self.assertEqual(speak("あ" * 4000, delivery="gentle")["input"], "あ" * 4000)
            self.assertEqual(speak("[test]試聴", options={})["input"], "[test]試聴")

    def test_pcm_stream_and_heartbeat(self):
        with self.client as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer internal-secret"}) as ws:
            self.assertEqual(ws.receive_json(), {"type": "ready"})
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json(), {"type": "pong"})
            ws.send_json({"type": "speak", "id": "one", "text": "もしもし。"})
            self.assertEqual(ws.receive_json(), {"type": "audio.start", "id": "one", "sample_rate": 48000})
            self.assertEqual(ws.receive_bytes() + ws.receive_bytes(), b"\x00\x00\x01\x00\x02\x00")
            self.assertEqual(ws.receive_json(), {"type": "audio.done", "id": "one"})
            self.assertEqual(self.requests[0]["instructions"], INSTRUCTIONS.strip())
            self.assertNotIn("model", self.requests[0])

    def test_cancel_releases_synthesis_and_socket_stays_connected(self):
        with self.client as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer internal-secret"}) as ws:
            ws.receive_json()
            ws.send_json({"type": "speak", "id": "first", "text": "待機"})
            self.assertEqual(ws.receive_json()["type"], "audio.start")
            ws.send_json({"type": "ping"})
            self.assertEqual(ws.receive_json(), {"type": "pong"})
            ws.send_json({"type": "cancel"})
            self.assertEqual(ws.receive_json(), {"type": "audio.cancelled"})
            ws.send_json({"type": "speak", "id": "second", "text": "次の文。"})
            self.assertEqual(ws.receive_json()["id"], "second")
            self.assertEqual(len(ws.receive_bytes() + ws.receive_bytes()), 6)
            self.assertEqual(ws.receive_json(), {"type": "audio.done", "id": "second"})

    def test_stream_forwards_first_sample_before_upstream_finishes(self):
        with self.client as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer internal-secret"}) as ws:
            ws.receive_json()
            ws.send_json({"type": "speak", "id": "stream", "text": "ストリーム検証"})
            self.assertEqual(ws.receive_json()["type"], "audio.start")
            self.assertEqual(ws.receive_bytes(), b"\x00\x00")
            self.release.set()
            self.assertEqual(ws.receive_bytes(), b"\x01\x00\x02\x00")
            self.assertEqual(ws.receive_json(), {"type": "audio.done", "id": "stream"})

    def test_complete_reply_is_one_upstream_request(self):
        text = "全文をそのまま渡します。文の区切りは音声サーバーに任せます。😊" * 30
        self.assertGreater(len(text), 200)
        with self.client as client, client.websocket_connect("/ws", headers={"Authorization": "Bearer internal-secret"}) as ws:
            ws.receive_json()
            ws.send_json({"type": "speak", "id": "full", "text": text})
            self.assertEqual(ws.receive_json()["type"], "audio.start")
            self.assertEqual(ws.receive_bytes() + ws.receive_bytes(), b"\x00\x00\x01\x00\x02\x00")
            self.assertEqual(ws.receive_json(), {"type": "audio.done", "id": "full"})
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(self.requests[0]["input"], text)


if __name__ == "__main__":
    unittest.main()
