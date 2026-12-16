"""Deploy with: npm run deploy:voice"""

import json
import os
import subprocess
import time
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parents[1] if modal.is_local() else Path("/app")
SPEECH_REV = "3e8468f12e8a8652ab94bc090023ebefcfb64bc0"
# Keep the encoder identity stable so existing reference caches remain valid.
ENCODER_MODEL = "irodori-tts-v5-mf"
CPU_REV = "22da4d90ac8ed938b1a3719993e9879544b27e5c"
PDD_MODEL = "/opt/pdd2.gguf"
PDD_SHA = "de80a83609274d9808ea59ddcafdf5ec6208b5e7c73aa273493a7b4250f59976"
APP_NAME = os.environ.get("MODAL_APP_NAME", "voice-chat-example")
SECRET_NAME = os.environ.get("MODAL_SECRET_NAME", "voice-chat-secret-example")
VOLUME_NAME = os.environ.get("MODAL_VOLUME_NAME", "voice-chat-data-example")


def cpu_threads(cpuinfo: str) -> int:
    """Size the speech worker pool. irodori-cpu selects the kernels independently."""
    for line in cpuinfo.splitlines():
        name, _, values = line.partition(":")
        if name.strip() == "flags":
            if {"avx512f", "avx512bw", "avx512vl", "avx512_vnni"}.issubset(values.split()):
                return 12
            break
    return 20


image = (
    modal.Image.from_registry("ubuntu:24.04", add_python="3.11")
    .apt_install("git", "patch", "cmake", "ninja-build", "g++", "curl", "ca-certificates")
    .pip_install("fastapi==0.162.4", "httpx==0.28.1")
    .run_commands(
        "git init -q /opt/speech",
        f"git -C /opt/speech fetch --depth=1 https://github.com/JiloTage/speech.cpp.git {SPEECH_REV}",
        "git -C /opt/speech checkout -q FETCH_HEAD",
        "git -C /opt/speech submodule update --init --depth=1 ggml",
        "cmake -G Ninja -S /opt/speech -B /opt/speech/build -DCMAKE_BUILD_TYPE=Release "
        "-DSPEECH_IRODORI_CPU=ON -DGGML_NATIVE=OFF -DGGML_CPU_ALL_VARIANTS=OFF "
        "-DGGML_AVX512=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON "
        "-DGGML_F16C=ON -DGGML_BMI2=ON -DGGML_SSE42=ON",
        "cmake --build /opt/speech/build --target speech-cli -j 4",
    )
    .env({"SPEECH_MODEL_DIR": "/opt/models", "SPEECH_NO_UPDATE_CHECK": "1", "SPEECH_IRODORI_CPU": "auto"})
    .run_commands(f"/opt/speech/build/speech pull {ENCODER_MODEL}")
    .run_commands(
        f"curl -fsSL --retry 3 -o {PDD_MODEL} "
        "https://huggingface.co/sakasegawa/Irodori-TTS-v5-Small-PDD-2step-GGUF/resolve/"
        "e74afc94f947742e59ffbbcd85f5ce6c851b72a5/Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf",
        f"echo '{PDD_SHA}  {PDD_MODEL}' | sha256sum -c -",
        "git init -q /opt/cpu",
        f"git -C /opt/cpu fetch --depth=1 https://github.com/nyosegawa/irodori-cpu.git {CPU_REV}",
        "git -C /opt/cpu checkout -q FETCH_HEAD",
    )
    .add_local_file(ROOT / "backend/irodori.patch", "/opt/irodori.patch", copy=True)
    .run_commands(
        "git -C /opt/cpu apply /opt/irodori.patch",
        "cmake -S /opt/cpu -B /opt/cpu/build -G Ninja -DCMAKE_BUILD_TYPE=Release",
        "cmake --build /opt/cpu/build --target irodori-cpu sentences-check -j 4 && /opt/cpu/build/sentences-check",
    )
    .env({"MODAL_APP_NAME": APP_NAME, "MODAL_SECRET_NAME": SECRET_NAME, "MODAL_VOLUME_NAME": VOLUME_NAME})
    .add_local_dir(ROOT / "backend", "/app/backend", ignore=["__pycache__", "*.pyc"])
    .add_local_dir(ROOT / "config", "/app/config")
    .add_local_dir(ROOT / "prompts", "/app/prompts")
)

app = modal.App(APP_NAME, image=image)
voice_data = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True, version=2)


@app.cls(
    # Leave room for the AVX2 pool to burst during synthesis without reserving more CPU between turns.
    cpu=(6, 20), memory=8192,
    min_containers=0, max_containers=1, scaledown_window=30,
    timeout=86400,
    secrets=[modal.Secret.from_name(SECRET_NAME)],
    volumes={"/data": voice_data},
)
@modal.concurrent(max_inputs=16)
class VoiceServer:
    @modal.enter()
    def start(self):
        self.voice = json.loads(Path("/app/config/voice.json").read_text(encoding="utf-8"))
        self.instructions = Path("/app/prompts/voice.txt").read_text(encoding="utf-8")
        try:
            cpuinfo = Path("/proc/cpuinfo").read_text(encoding="ascii", errors="replace")
        except OSError:
            cpuinfo = ""
        threads = cpu_threads(cpuinfo)
        command = ["/opt/cpu/build/irodori-cpu", "serve", PDD_MODEL,
                   "--host", "127.0.0.1", "--port", "8080", "--precision", "int8",
                   "--threads", str(threads)]
        reference = Path("/app/backend/voices/reference.voice.gguf")
        # shortcut: voice=none can vary between sentences; supply a reference voice to fix the speaker.
        if reference.exists():
            command += ["--add-voice", f"reference={reference}"]
        # The packed kernels have their own pool. Bound ggml's OpenMP team separately.
        self.process = subprocess.Popen(command, env={**os.environ, "OMP_THREAD_LIMIT": "12"})
        try:
            self._prepare(threads)
        except BaseException:
            self.process.terminate()
            raise

    def _prepare(self, threads):
        deadline = time.monotonic() + 240
        # Import FastAPI and prepare the ASGI app while irodori-cpu loads the model.
        import sys
        sys.path.insert(0, "/app")
        import httpx
        from backend.settings import VoiceSettings

        VoiceSettings("/data", self.voice, self.instructions).prefetch()
        from backend.reference import ReferenceEncoder
        from backend.server import create_app

        encoder = ReferenceEncoder("/opt/speech/build/speech", ENCODER_MODEL, SPEECH_REV, threads)
        self.api = create_app(os.environ["MODAL_API_TOKEN"], self.voice, self.instructions,
                              commit=voice_data.commit, encoder=encoder, voice_dir=Path("/tmp/aiphone-voices"))
        with httpx.Client(base_url="http://127.0.0.1:8080", timeout=120) as client:
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError("irodori-cpu exited during startup; inspect Modal logs")
                try:
                    if client.get("/health").is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
            else:
                raise RuntimeError("irodori-cpu startup timed out")

    @modal.exit()
    def stop(self):
        if hasattr(self, "process"):
            self.process.terminate()

    @modal.asgi_app()
    def web(self):
        return self.api
