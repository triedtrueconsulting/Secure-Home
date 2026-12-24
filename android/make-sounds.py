"""Makes the app's alert sounds: python3 make-sounds.py (needs numpy and FFmpeg).

Struck wooden bars, like a marimba, instead of a beep: a soft start, a warm tone that
fades by itself, and notes from one chord. The notes are high enough for a phone's
small speaker, but below the shrill range.
"""

import subprocess
from pathlib import Path

import numpy as np

RATE = 44100
OUT = Path(__file__).parent / "app/res/raw"
C5, E5, G5, A5, C6, E6, G6 = 523.3, 659.3, 784.0, 880.0, 1046.5, 1318.5, 1568.0

# Each note: when it starts, its pitch and how hard it is struck
SOUNDS = {
    # Two notes going up: "have a look"
    "notice": (1.6, [(0.00, G5, 0.8), (0.17, C6, 1.0)]),
    # A rising phrase, twice. Longer and fuller, so it wakes someone without a siren.
    "urgent": (
        3.4,
        [
            (start + at, pitch, force)
            for start in (0.0, 1.25)
            for at, pitch, force in (
                (0.00, C5, 0.9),
                (0.00, G5, 0.7),
                (0.18, E5, 0.9),
                (0.18, C6, 0.8),
                (0.36, G5, 1.0),
                (0.36, E6, 0.9),
                (0.62, C6, 1.0),
                (0.62, G6, 0.6),
            )
        ],
    ),
    # Two notes going down: something went away
    "lost": (1.6, [(0.00, A5, 0.8), (0.22, E5, 0.9)]),
}


def bar(pitch: float, seconds: float) -> np.ndarray:
    time = np.arange(int(seconds * RATE)) / RATE
    # A marimba bar rings at its note and, briefly, at about 4 and 10 times that.
    tone = np.sin(2 * np.pi * pitch * time) * np.exp(-time * 4.5)
    tone += 0.28 * np.sin(2 * np.pi * pitch * 2 * time) * np.exp(-time * 7)
    tone += 0.12 * np.sin(2 * np.pi * pitch * 3.93 * time) * np.exp(-time * 22)
    tone += 0.03 * np.sin(2 * np.pi * pitch * 9.2 * time) * np.exp(-time * 60)
    return tone * np.minimum(time / 0.004, 1)  # no click at the start


def room(sound: np.ndarray) -> np.ndarray:
    """A little space around it: a few quiet, ever softer echoes."""
    wet = sound.copy()
    for delay, level in ((0.029, 0.16), (0.047, 0.12), (0.071, 0.09), (0.113, 0.05)):
        shift = int(delay * RATE)
        wet[shift:] += level * sound[:-shift]
    return wet


def make(name: str, seconds: float, notes: list[tuple[float, float, float]]) -> None:
    sound = np.zeros(int(seconds * RATE))
    for start, pitch, force in notes:
        first = int(start * RATE)
        sound[first:] += force * bar(pitch, seconds)[: len(sound) - first]
    sound = room(sound)
    fade = int(0.15 * RATE)
    sound[-fade:] *= np.linspace(1, 0, fade)
    sound = np.tanh(1.2 * sound / np.abs(sound).max()) / np.tanh(1.2) * 0.8
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
        + ["-f", "f32le", "-ar", str(RATE), "-ac", "1", "-i", "-"]
        + ["-map_metadata", "-1", "-c:a", "libvorbis", "-q:a", "4"]
        + [str(OUT / f"{name}.ogg")],
        input=sound.astype("<f4").tobytes(),
        check=True,
    )


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (seconds, notes) in SOUNDS.items():
        make(name, seconds, notes)
