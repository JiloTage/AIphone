"""Keep a regenerable speech.cpp voice next to its original recording."""

import hashlib
import logging
import os
import subprocess
import tempfile
from contextlib import suppress
from pathlib import Path


class ReferenceEncoder:
    def __init__(self, executable, model, revision, threads):
        self.command = [executable, "voice", model, "--device", "cpu", "--threads", str(threads)]
        self.version = f"{model}/{revision}".encode()

    def __call__(self, recording):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.wav"
            output = Path(directory) / "speaker.gguf"
            source.write_bytes(recording)
            subprocess.run(
                [*self.command, str(source), str(output)], check=True, timeout=90,
                env={**os.environ, "OMP_THREAD_LIMIT": "12"},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return output.read_bytes()


def prepare(encoder, path, recording):
    """Return the native voice and whether the caller needs to commit the new file."""
    key = hashlib.sha256(encoder.version + hashlib.sha256(recording).digest()).digest()
    try:
        cached = path.read_bytes()
    except FileNotFoundError:
        pass
    except OSError:
        logging.warning("Cannot read the prepared voice. Using the recording.")
        return recording, False
    else:
        data = cached[64:]
        if cached[:32] == key and data.startswith(b"GGUF") and cached[32:64] == hashlib.sha256(data).digest():
            return data, False

    try:
        data = encoder(recording)
        if not data.startswith(b"GGUF"):
            raise OSError("Invalid encoder output")
    except (OSError, subprocess.SubprocessError):
        logging.warning("Could not prepare a voice. Using the original WAV.")
        return recording, False

    # The settings lock serializes publication with deletion. A live call may
    # still hold a snapshot of a recording that has since been removed.
    temporary = path.with_suffix(".pending")
    try:
        if not path.with_suffix(".wav").is_file():
            return data, False
        temporary.write_bytes(key + hashlib.sha256(data).digest() + data)
        temporary.replace(path)
        return data, True
    except OSError:
        logging.warning("Cannot save the prepared voice. It will only be used in this process.")
        return data, False
    finally:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


def publish_voice(directory, name, data):
    """Publish a per-container voice atomically, including for calls holding an older snapshot."""
    if len(name) != 38 or not name.startswith("saved_") or not all(c in "0123456789abcdef" for c in name[6:]):
        raise ValueError("Invalid voice name")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        target = Path(temp) / "voice.gguf"
        if data.startswith(b"GGUF"):
            target.write_bytes(data)
        else:
            # A missing or failed speech.cpp cache still leaves the original WAV.
            source = Path(temp) / "source.wav"
            source.write_bytes(data)
            try:
                subprocess.run(["/opt/cpu/build/irodori-cpu", "voice", "--threads", "12", "--model", "/opt/pdd2.gguf",
                                str(source), str(target)], check=True, timeout=90)
            except subprocess.SubprocessError as exc:
                raise ValueError("Voice encoding failed") from exc
        target.replace(directory / (name + ".gguf"))
