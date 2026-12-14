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
