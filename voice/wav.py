"""WAV files, with the standard library only.

Every engine hands the layer speech in its own way: Kokoro as float samples,
Piper straight into a file, a local voice app as bytes over HTTP. All of it
ends as one kind of file: 16-bit PCM WAV.
"""

from __future__ import annotations

import io
import os
import subprocess
import wave
from pathlib import Path

# Formats a local server may send although WAV was asked for (OpenAI's
# default is mp3). They are converted with the bundled FFmpeg; anything that
# is not audio at all is refused.
_OTHER_AUDIO = (b"ID3", b"fLaC", b"OggS")


class NotAudio(ValueError):
    """The bytes are not a sound file."""


def info(path: Path) -> tuple[int, float]:
    """(sample rate, seconds) of a PCM WAV file."""
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        return rate, (w.getnframes() / rate if rate else 0.0)


def write_samples(path: Path, samples, rate: int) -> None:
    """Float samples (-1..1, mono) as 16-bit PCM.

    The same numbers python-soundfile writes for PCM_16 (each sample times
    32768, rounded down, held to the 16-bit range), so files made before the
    voice layer and after it are the same bytes.
    """
    import numpy as np

    pcm = np.clip(np.floor(np.asarray(samples, dtype=np.float64) * 32768.0), -32768, 32767).astype("<i2")
    _write(path, [pcm.tobytes()], 1, 2, int(rate))


# Quieter than this (a thousandth of full level, the same line the built-in
# voice draws for its own output) is silence, not speech.
SILENT_BELOW = 33


def peak(path: Path) -> int | None:
    """The loudest sample of a PCM WAV on the 16-bit scale (0..32768), or
    None when the file can't be read. Standard library only."""
    import sys
    from array import array

    try:
        with wave.open(str(path), "rb") as w:
            width = w.getsampwidth()
            frames = w.readframes(w.getnframes())
    except (OSError, wave.Error, EOFError, ValueError):
        return None
    if width == 1:  # 8-bit WAV is unsigned, with silence at 128
        return max((abs(v - 128) for v in frames), default=0) * 256
    if width not in (2, 3, 4):
        return None
    frames = frames[: len(frames) - len(frames) % width]
    if not frames:
        return 0
    # The top two bytes of every sample are its 16-bit value.
    top = bytearray(2 * (len(frames) // width))
    top[0::2] = frames[width - 2::width]
    top[1::2] = frames[width - 1::width]
    samples = array("h")
    samples.frombytes(bytes(top))
    if sys.byteorder == "big":
        samples.byteswap()
    return max(max(samples), -min(samples))


def is_silent(path: Path) -> bool:
    """True for a WAV with no sound in it (an unreadable file is not called
    silent: that is another fault)."""
    loudest = peak(path)
    return loudest is not None and loudest < SILENT_BELOW


def to_full_level(path: Path, most: float = 10.0) -> bool:
    """Make a 16-bit PCM WAV as loud as it can be without changing its sound:
    every sample times the same number, so the loudest one reaches the top.

    That is the level Piper hands dubbing each sentence at. `most` caps the
    gain (20 dB), so a take that is next to silent is not turned into noise.
    True when the file was rewritten; a file that is not 16-bit PCM, is
    silent, or is already there is left as it is. Standard library only.
    """
    import sys
    from array import array

    path = Path(path)
    try:
        with wave.open(str(path), "rb") as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (OSError, wave.Error, EOFError, ValueError):
        return False
    if width != 2 or not frames:
        return False
    samples = array("h")
    samples.frombytes(frames[: len(frames) - len(frames) % 2])
    if sys.byteorder == "big":
        samples.byteswap()
    peak = max(max(samples), -min(samples))
    if peak <= 0:
        return False
    gain = min(float(most), 32767.0 / peak)
    if gain <= 1.01:
        return False
    louder = array("h", [max(-32768, min(32767, int(round(v * gain)))) for v in samples])
    if sys.byteorder == "big":
        louder.byteswap()
    _write(path, [louder.tobytes()], channels, 2, rate)
    return True


def _write(path: Path, chunks: list[bytes], channels: int, width: int, rate: int) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        with wave.open(str(part), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            for chunk in chunks:
                w.writeframes(chunk)
        os.replace(part, path)
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass


def _is_wav(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _is_other_audio(data: bytes) -> bool:
    if any(data.startswith(magic) for magic in _OTHER_AUDIO):
        return True
    # A bare MPEG audio frame: eleven set bits, then a layer that is not 0.
    return len(data) > 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0 and (data[1] & 0x06) != 0


_MP3_KBITS = {True: (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
              False: (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
# What an mp3 encoder puts before the sound and a decoder leaves there when
# the file does not say so: LAME's 576 samples and the decoder's own 529.
MP3_DELAY = 1105


def _mp3_frame(data: bytes, at: int) -> tuple[int, int] | None:
    """(length, sample rate) of the mp3 frame that starts at `at`, or None."""
    if at + 4 > len(data) or data[at] != 0xFF or (data[at + 1] & 0xE6) != 0xE2:
        return None              # no sync, or not layer III
    version, third = (data[at + 1] >> 3) & 3, data[at + 2]
    kbits, rate = third >> 4, (third >> 2) & 3
    if version == 1 or kbits in (0, 15) or rate == 3:
        return None
    hertz = _MP3_RATES[version][rate]
    size = (144 if version == 3 else 72) * _MP3_KBITS[version == 3][kbits - 1] * 1000 // hertz
    return size + ((third >> 1) & 1), hertz


def _first_mp3_frame(data: bytes) -> tuple[int, int] | None:
    """(where, length) of an mp3's first frame, after its ID3 tag, or None
    when the bytes are no mp3. The frame after it is looked at too, since raw
    samples can look like one frame's start."""
    at = 0
    if data.startswith(b"ID3") and len(data) > 10:
        size = 0
        for byte in data[6:10]:
            size = size << 7 | (byte & 0x7F)
        at = 10 + size + (10 if data[5] & 0x10 else 0)
    first = _mp3_frame(data, at)
    if first is None:
        return None
    after = at + first[0]
    if after + 4 <= len(data):
        second = _mp3_frame(data, after)
        if second is None or second[1] != first[1]:
            return None
    return at, first[0]


def says_its_format(data: bytes) -> bool:
    """Whether the bytes themselves say they are a sound file (WAV, mp3,
    FLAC or Ogg), so they are not bare samples."""
    return _is_wav(data) or data.startswith(_OTHER_AUDIO) or _first_mp3_frame(data) is not None


def unstated_delay(data: bytes) -> int:
    """Samples of silence that FFmpeg leaves at the start of an mp3 because
    the file has no header saying how many there are; 0 for any other sound.
    (With the header, an Xing or Info frame the encoder signed, FFmpeg takes
    the silence off.)"""
    first = _first_mp3_frame(data)
    if first is None:
        return 0
    frame = data[first[0]: first[0] + first[1]]
    header = max(frame.find(b"Xing"), frame.find(b"Info"))
    stated = header >= 0 and any(name in frame[header:] for name in (b"LAME", b"Lavf", b"Lavc"))
    return 0 if stated else MP3_DELAY


def _read_pcm(data: bytes) -> tuple[bytes, int, int, int] | None:
    """(frames, channels, sample width, rate) of a PCM WAV, or None when it
    is a WAV the standard library cannot read (float samples, for one)."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            # A streamed WAV may claim a length it does not have (0xFFFFFFFF);
            # readframes hands back what is really there.
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError, ValueError):
        return None
    if channels not in (1, 2) or width not in (1, 2, 3, 4) or not 4000 <= rate <= 192000:
        return None
    frames = frames[: len(frames) - len(frames) % (channels * width)]
    return frames, channels, width, rate


def _convert(data: bytes, out: Path) -> None:
    """Any audio FFmpeg can read, as 16-bit PCM WAV at `out`."""
    from core.binaries import ffmpeg

    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(
            [ffmpeg(), "-y", "-v", "error", "-nostdin", "-i", "pipe:0", "-vn", "-c:a", "pcm_s16le",
             "-f", "wav", str(out)],
            input=data, capture_output=True, timeout=300,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise NotAudio(f"the sound could not be read ({e.__class__.__name__})") from None
    if r.returncode != 0 or not out.exists() or out.stat().st_size <= 44:
        raise NotAudio("the sound could not be read")


def save_answers(answers: list[bytes], out: Path) -> tuple[int, float]:
    """The sound files a server sent, in order, as one PCM WAV at `out`.

    Returns (sample rate, seconds). NotAudio when a piece is not a sound
    file (an HTML error page with a 200, say), is empty, or does not match
    the pieces before it.
    """
    out = Path(out)
    pieces: list[tuple[bytes, int, int, int]] = []
    for n, data in enumerate(answers):
        got = _read_pcm(data) if _is_wav(data) else None
        if got is None:
            if not (_is_wav(data) or _is_other_audio(data)):
                raise NotAudio("the voice app did not send a sound file")
            scratch = out.with_name(f"{out.name}.{n}.conv.wav")
            try:
                _convert(data, scratch)
                got = _read_pcm(scratch.read_bytes())
            finally:
                if scratch.exists():
                    try:
                        scratch.unlink()
                    except OSError:
                        pass
            if got is None:
                raise NotAudio("the sound could not be read")
        if not got[0]:
            raise NotAudio("the voice app sent a sound file with nothing in it")
        if pieces and got[1:] != pieces[0][1:]:
            raise NotAudio("the voice app changed its sound format part-way through")
        pieces.append(got)
    if not pieces:
        raise NotAudio("the voice app sent nothing")
    _frames, channels, width, rate = pieces[0]
    _write(out, [p[0] for p in pieces], channels, width, rate)
    total = sum(len(p[0]) for p in pieces) // (channels * width)
    return rate, total / rate
