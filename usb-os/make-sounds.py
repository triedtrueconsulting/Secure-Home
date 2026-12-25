"""Makes the sounds for the Sounds page: python3 make-sounds.py

Needs numpy, FFmpeg and, for the spoken ones, pico2wave (libttspico-utils in Ubuntu).
Everything is made here from scratch, so nobody else holds rights to the sounds. The
computer that plays them only needs the finished files.

A camera's speaker plays nothing above 3.4 kHz and little below 300 Hz, so the main
part of every sound lies in between.
"""

import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

RATE = 22050
OUT = Path(__file__).parent / "secure_home/sounds"
SPOKEN = {
    "on-camera": "Attention. You are on camera, and you are being recorded. "
    "This is private property. Please leave now.",
    "help": "Hello. Can I help you?",
}
random = np.random.default_rng(7)  # the same sounds every time


def clock(seconds: float) -> np.ndarray:
    return np.arange(int(seconds * RATE)) / RATE


def turns(pitch: np.ndarray) -> np.ndarray:
    """How far a tone with a changing pitch has come, for sin()."""
    return 2 * np.pi * np.cumsum(pitch) / RATE


def buzz(phase: np.ndarray, parts: int, falling: float = 1.0) -> np.ndarray:
    """A tone with overtones. The faster they fall off, the softer it is."""
    return sum(np.sin(n * phase) / n**falling for n in range(1, parts + 1))


def edges(sound: np.ndarray, start: float = 0.01, end: float = 0.03) -> np.ndarray:
    """No clicks where a sound begins and ends."""
    time = np.arange(len(sound)) / RATE
    return sound * np.clip(np.minimum(time / start, time[::-1] / end), 0, 1)


def band(sound: np.ndarray, low: float, high: float) -> np.ndarray:
    """Only what lies between two pitches."""
    spectrum = np.fft.rfft(sound)
    pitch = np.fft.rfftfreq(len(sound), 1 / RATE)
    spectrum *= 1 / (1 + (low / np.maximum(pitch, 1)) ** 6) / (1 + (pitch / high) ** 6)
    return np.fft.irfft(spectrum, len(sound))


def noise(seconds: float, low: float, high: float) -> np.ndarray:
    return band(random.standard_normal(int(seconds * RATE)), low, high)


def mix(seconds: float, parts: list[tuple[float, np.ndarray]]) -> np.ndarray:
    whole = np.zeros(int(seconds * RATE))
    for start, sound in parts:
        first = int(start * RATE)
        whole[first : first + len(sound)] += sound[: len(whole) - first]
    return whole


# To warn


def siren() -> np.ndarray:
    """Up and down, four times."""
    time = clock(8)
    pitch = 1100 - 500 * np.cos(2 * np.pi * time / 2)
    return edges(buzz(turns(pitch), 5), 0.05, 0.3)


def air_horn() -> np.ndarray:
    def blast(seconds: float) -> np.ndarray:
        time = clock(seconds)
        rise = 1 - 0.12 * np.exp(-time * 30)
        horns = sum(buzz(turns(pitch * rise), 9, 0.7) for pitch in (415, 523, 622))
        return edges(horns, 0.015, 0.06)

    return mix(3.2, [(0, blast(0.35)), (0.5, blast(0.35)), (1.0, blast(2.1))])


def alarm_bell() -> np.ndarray:
    """A hammer hitting a metal bell 14 times a second."""
    time = clock(0.6)
    ring = sum(
        level * np.sin(2 * np.pi * pitch * time) * np.exp(-time * fade)
        for pitch, level, fade in (
            (880, 0.6, 6),
            (1390, 1.0, 8),
            (2210, 0.8, 11),
            (2960, 0.6, 15),
            (4400, 0.3, 25),
        )
    )
    ring[:120] += 0.6 * random.standard_normal(120)
    return edges(mix(5, [(hit / 14, ring) for hit in range(62)]))


def whistle() -> np.ndarray:
    """A sports whistle: two tones close together, and the pea rattling in it."""

    def blow(seconds: float) -> np.ndarray:
        time = clock(seconds)
        rattle = 0.5 + 0.5 * np.sin(2 * np.pi * 38 * time)
        pitch = 2650 + 90 * rattle
        tone = np.sin(turns(pitch)) + 0.7 * np.sin(turns(pitch * 1.07))
        air = 0.5 * noise(seconds, 2000, 3400)
        return edges((tone + air) * (0.45 + 0.55 * rattle), 0.02, 0.05)

    return mix(2.6, [(0, blow(0.3)), (0.45, blow(0.3)), (0.9, blow(1.6))])


def spoken(text: str) -> np.ndarray:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "voice.wav"
        subprocess.run(["pico2wave", "-l", "en-US", "-w", path, text], check=True)
        with wave.open(str(path)) as file:
            rate = file.getframerate()
            voice = np.frombuffer(file.readframes(file.getnframes()), "<i2") / 32768
    places = np.arange(int(len(voice) / rate * RATE)) * rate / RATE
    voice = band(np.interp(places, np.arange(len(voice)), voice), 250, 8000)
    # Quiet parts are made louder, so that every word carries outdoors.
    return np.tanh(4 * voice / np.abs(voice).max())


def on_camera() -> np.ndarray:
    """Two notes first, so that people listen."""
    time = clock(0.5)
    chime = [
        (start, edges(np.sin(2 * np.pi * pitch * time) * np.exp(-time * 4)))
        for start, pitch in ((0, 988), (0.35, 784))
    ]
    voice = spoken(SPOKEN["on-camera"])
    return mix(1.0 + len(voice) / RATE, [*chime, (0.95, voice)])


# To laugh


def sad_trombone() -> np.ndarray:
    def note(pitch: float, seconds: float, wobble: float) -> np.ndarray:
        time = clock(seconds)
        slide = pitch * (1 - 0.06 * np.exp(-time * 25))
        slide *= 1 + wobble * np.sin(2 * np.pi * 5.5 * time) * np.minimum(time / 0.3, 1)
        # A mute that opens on every note: "wah"
        phase, mute = turns(slide), 1 - np.exp(-time * 14)
        tone = sum(np.sin(n * phase) / n**0.6 * mute ** (n / 3) for n in range(1, 11))
        return edges(tone, 0.02, 0.08)

    long = note(247, 1.7, 0.035)
    long *= np.linspace(1, 0.5, len(long))
    return mix(
        3.4,
        [
            (0, note(294, 0.42, 0)),
            (0.5, note(277, 0.42, 0)),
            (1.0, note(262, 0.42, 0)),
            (1.5, long),
        ],
    )


def drum_joke() -> np.ndarray:
    """Ba dum, tss."""

    def drum(pitch: float) -> np.ndarray:
        time = clock(0.35)
        skin = np.sin(turns(pitch * (1 + 0.8 * np.exp(-time * 35))))
        skin += 0.5 * np.sin(turns(1.6 * pitch * (1 + 0.5 * np.exp(-time * 35))))
        stick = noise(0.35, 800, 5000) * np.exp(-time * 70)
        return skin * np.exp(-time * 13) + stick / np.abs(stick).max()

    crash = noise(1.6, 1000, 10000) * np.exp(-clock(1.6) * 3.2)
    crash *= 1.1 / np.abs(crash).max()
    return edges(mix(2.3, [(0, drum(260)), (0.2, drum(180)), (0.55, crash)]), 0.001)


def clown_horn() -> np.ndarray:
    def honk(seconds: float) -> np.ndarray:
        time = clock(seconds)
        pitch = 370 * (1 + 0.15 * np.exp(-time * 40)) * (1 - 0.12 * time / seconds)
        reed = np.tanh(3 * np.sin(turns(pitch)) + 1.2)  # lopsided, so it is nasal
        return edges(band(reed - reed.mean(), 350, 3000), 0.01, 0.05)

    return mix(1.3, [(0, honk(0.22)), (0.32, honk(0.22)), (0.8, honk(0.4))])


def boing() -> np.ndarray:
    """A spring: a wobble that gets faster and smaller."""
    time = clock(1.6)
    wobble = np.sin(turns(9 + 14 * time)) * np.exp(-time * 2)
    pitch = 330 + 160 * time + 150 * wobble
    return edges(buzz(turns(pitch), 6, 1.2) * np.exp(-time * 2.2), 0.003, 0.2)


def whoopee_cushion() -> np.ndarray:
    """Air squeezed past rubber: flaps that are never quite evenly spaced."""
    parts, at = [], 0.0
    length = 1.5
    while at < length:
        done = at / length
        pitch = 95 + 45 * np.sin(2.6 * np.pi * done) - 25 * done
        time = clock(0.03)
        flap = np.sin(2 * np.pi * 480 * time) * np.exp(-time * 160)
        flap += 0.6 * np.sin(2 * np.pi * 900 * time) * np.exp(-time * 220)
        parts.append((at, flap * random.uniform(0.6, 1) * (1 - 0.5 * done)))
        at += random.uniform(0.82, 1.18) / pitch
    air = 0.12 * noise(length, 500, 2500)
    return edges(mix(1.7, [*parts, (0, air)]), 0.01, 0.15)


def slide_whistle() -> np.ndarray:
    """Up, and then all the way down."""
    time = clock(2.4)
    pitch = np.interp(time, [0, 0.8, 1.0, 2.4], [600, 2100, 2100, 450])
    pitch = pitch * (1 + 0.012 * np.sin(2 * np.pi * 6 * time))
    tone = np.sin(turns(pitch)) + 0.15 * np.sin(2 * turns(pitch))
    return edges(tone + 0.06 * noise(2.4, 800, 4000), 0.03, 0.2)


SOUNDS = {
    "siren": siren,
    "air-horn": air_horn,
    "alarm-bell": alarm_bell,
    "whistle": whistle,
    "on-camera": on_camera,
    "help": lambda: spoken(SPOKEN["help"]),
    "sad-trombone": sad_trombone,
    "drum-joke": drum_joke,
    "clown-horn": clown_horn,
    "boing": boing,
    "whoopee-cushion": whoopee_cushion,
    "slide-whistle": slide_whistle,
}


def save(name: str, sound: np.ndarray) -> None:
    # Squeezed a little, because small speakers need the loudness.
    sound = np.tanh(1.6 * sound / np.abs(sound).max()) / np.tanh(1.6) * 0.92
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
        + ["-f", "f32le", "-ar", str(RATE), "-ac", "1", "-i", "-"]
        + ["-map_metadata", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact"]
        + ["-c:a", "libvorbis", "-q:a", "4", str(OUT / f"{name}.ogg")],
        input=sound.astype("<f4").tobytes(),
        check=True,
    )


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, make in SOUNDS.items():
        save(name, make())
