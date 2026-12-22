"""Records generated sound from a sound server with virtual devices and measures the result.

    python3 tests/linux/verify.py target/debug/examples/linux_check [scenario ...]

It needs numpy, `pactl`, `pacat` and a server started with `sound-server.sh start` and `devices`.
Run it in a container only. It records whole outputs and restarts the sound server.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
RATE = 16_000
WORK = Path(tempfile.mkdtemp(prefix="capture-"))
CHECK = sys.argv[1]
failures: list[str] = []


def expect(name: str, value: object, ok: bool) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}: {value}")
    if not ok:
        failures.append(name)


def pactl(*arguments: str) -> str:
    done = subprocess.run(["pactl", *arguments], capture_output=True, text=True, timeout=10)
    return done.stdout.strip()


def server(*steps: str) -> None:
    for step in steps:
        subprocess.run(["sh", str(HERE / "sound-server.sh"), step], check=True, stdout=-3)


def is_pulseaudio() -> bool:
    return "Server Name: pulseaudio" in pactl("info")


class LowLatency:
    """Keeps PulseAudio's null sinks from playing up to two seconds ahead.

    A null sink that nobody listens to starts a new sound up to a second late, which a sound card
    does not. Without this the tests would measure that.
    """

    def __enter__(self) -> None:
        names = ("speakers", "headset", "room") if is_pulseaudio() else ()
        self.listeners = [
            subprocess.Popen(
                ["parec", "--latency-msec=40", f"--device={name}.monitor"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for name in names
        ]
        time.sleep(2 if names else 0)

    def __exit__(self, *_: object) -> None:
        for listener in self.listeners:
            listener.kill()
            listener.wait()


class Player:
    """A copy of `pacat` under its own name, because that is how two apps differ."""

    def __init__(self, app: str, sound: np.ndarray, device: str = "speakers") -> None:
        program = WORK / app
        if not program.exists():
            shutil.copy("/usr/bin/pacat", program)
        file = WORK / f"{app}-{time.monotonic_ns()}.f32"
        np.repeat(sound.astype("<f4"), 2).tofile(file)
        flags = "--playback --raw --format=float32le --rate=48000 --channels=2 --latency-msec=60"
        self.process = subprocess.Popen([program, *flags.split(), f"--device={device}", file])
        self.started = time.monotonic()

    def stop(self) -> None:
        self.process.kill()
        self.process.wait()


def tone(hertz: float, level: float, seconds: float = 60) -> np.ndarray:
    return level * np.sin(2 * np.pi * hertz * np.arange(int(48_000 * seconds)) / 48_000)


def noise(seconds: float) -> np.ndarray:
    return np.random.default_rng(1).normal(0, 0.1, int(48_000 * seconds))


class Recording:
    def __init__(self, mic: str, system: str, seconds: float) -> None:
        self.folder = Path(tempfile.mkdtemp(dir=WORK))
        self.seconds = seconds
        self.process = subprocess.Popen(
            [CHECK, "record", str(self.folder), str(seconds), mic, system],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.process.stdout
        assert "開始" in self.process.stdout.readline(), "the recording did not start"
        self.started = time.monotonic()
        self.lines: list[str] = []
        self.reader = threading.Thread(target=self.lines.extend, args=(self.process.stdout,))
        self.reader.start()

    def wait_until(self, second: float) -> None:
        time.sleep(max(0.0, self.started + second - time.monotonic()))

    def finish(self) -> tuple[np.ndarray, np.ndarray]:
        self.process.wait(self.seconds + 20)
        self.reader.join()
        mic, system = (
            np.fromfile(self.folder / name, "<i2") / 32768 for name in ("mic.pcm", "system.pcm")
        )
        expect("both tracks have the same length", (len(mic), len(system)), len(mic) == len(system))
        length = len(mic) / RATE
        expect("length in s", length, abs(length - self.seconds) < 0.2)
        print("      " + self.lines[-1].strip())
        return mic, system

    def events(self) -> list[str]:
        found = [line.strip() for line in self.lines if "接上" in line or "中斷" in line]
        print("".join(f"      {line}\n" for line in found), end="")
        return found


def level(sound: np.ndarray, hertz: float, start: float, end: float) -> float:
    """The amplitude of one tone, as the median of tenths of a second."""
    size = RATE // 10
    first, last = int(start * RATE), int(end * RATE) - size
    wave = np.exp(-2j * np.pi * hertz * np.arange(size) / RATE) * np.hanning(size) * 4 / size
    return float(np.median([abs(sound[i : i + size] @ wave) for i in range(first, last, size)]))


def heard(sound: np.ndarray, threshold: float = 0.02) -> list[tuple[float, float]]:
    """From when to when there is sound, in seconds.

    Pauses under 100 ms do not count, because PipeWire skips periods when the computer is busy.
    """
    loud = np.flatnonzero(np.abs(sound) > threshold)
    if not len(loud):
        return []
    breaks = np.flatnonzero(np.diff(loud) > 0.1 * RATE)
    starts, ends = loud[np.r_[0, breaks + 1]], loud[np.r_[breaks, len(loud) - 1]]
    return [(round(a / RATE, 3), round(b / RATE, 3)) for a, b in zip(starts, ends, strict=True)]


def delay_ms(late: np.ndarray, early: np.ndarray) -> float:
    size = 2 * len(late)
    cross = np.fft.irfft(np.fft.rfft(late, size) * np.conj(np.fft.rfft(early, size)), size)
    peak = int(np.argmax(cross))
    left, top, right = cross[peak - 1], cross[peak], cross[(peak + 1) % size]
    exact = peak + (left - right) / (2 * (left - 2 * top + right))
    return (exact if exact < size / 2 else exact - size) / RATE * 1000


def lists() -> None:
    players = [Player("alpha", tone(440, 0.3)), Player("alpha", tone(550, 0.3))]
    time.sleep(1)
    text = subprocess.run([CHECK], capture_output=True, text=True).stdout
    for player in players:
        player.stop()
    microphones = text.split("輸出裝置")[0]
    expect("monitors among the microphones", "monitor" in microphones, "monitor" not in microphones)
    expect("the microphone is listed", "Microphone" in microphones, "Microphone" in microphones)
    expect("times the app is listed", text.count("app:alpha"), text.count("app:alpha") == 1)


def one_app() -> None:
    players = [Player("alpha", tone(440, 0.4)), Player("beta", tone(1000, 0.4))]
    time.sleep(1.5)
    recording = Recording("none", "app:alpha", 8)
    recording.wait_until(3)
    players.append(Player("alpha", tone(700, 0.2), "headset"))
    _, system = recording.finish()
    for player in players:
        player.stop()
    own, later, other = (level(system, hertz, 4.5, 7.5) for hertz in (440, 700, 1000))
    expect("level of the app, played at 0.4", round(own, 4), abs(own - 0.4) < 0.01)
    expect("its later stream on another device, 0.2", round(later, 4), abs(later - 0.2) < 0.005)
    expect("level of the other app", f"{other:.6f}", other < 0.0005)


def whole_output() -> None:
    players = [Player("alpha", tone(440, 0.4)), Player("beta", tone(1000, 0.2))]
    time.sleep(1.5)
    _, system = Recording("none", "output:default", 5).finish()
    for player in players:
        player.stop()
    first, second = (level(system, hertz, 1.5, 4.5) for hertz in (440, 1000))
    expect("level of the first app, played at 0.4", round(first, 4), abs(first - 0.4) < 0.01)
    expect("level of the second app, played at 0.2", round(second, 4), abs(second - 0.2) < 0.005)


def alignment() -> None:
    """The microphone hears the speakers, first directly and then 100 ms later."""
    direct = pactl(
        "load-module", "module-remap-source", "master=speakers.monitor", "source_name=at"
    )
    for name, system in (("whole output", "output:speakers"), ("one app", "app:alpha")):
        player = Player("alpha", noise(20), "speakers")
        time.sleep(1.5)
        mic, sound = Recording("at", system, 6).finish()
        player.stop()
        measured = [
            delay_ms(mic[s : s + RATE], sound[s : s + RATE]) for s in range(32000, 80000, RATE)
        ]
        text = " ".join(f"{value:.2f}" for value in measured)
        # PipeWire hands over an app's sound one period before the sink's monitor has it.
        expect(
            f"{name}, microphone behind system in ms",
            text,
            -5 < min(measured) and max(measured) < 25,
        )
    pactl("unload-module", direct)
    loop = pactl(
        "load-module", "module-loopback", "source=speakers.monitor", "sink=room", "latency_msec=100"
    )
    player = Player("alpha", noise(20), "speakers")
    time.sleep(4)
    mic, sound = Recording("mic", "output:speakers", 6).finish()
    player.stop()
    pactl("unload-module", loop)
    measured = [delay_ms(mic[s : s + RATE], sound[s : s + RATE]) for s in range(32000, 80000, RATE)]
    text = " ".join(f"{value:.2f}" for value in measured)
    expect("through a 100 ms loopback, in ms", text, all(80 < value < 130 for value in measured))


def gaps() -> None:
    bursts = np.concatenate([tone(440, 0.4, 1), np.zeros(96_000)] * 3)
    recording = Recording("none", "output:speakers", 13)
    recording.wait_until(1)
    player = Player("alpha", bursts, "speakers")
    recording.wait_until(10)
    pactl("suspend-sink", "speakers", "1")
    recording.wait_until(11.5)
    pactl("suspend-sink", "speakers", "0")
    late = Player("alpha", tone(440, 0.4, 1), "speakers")
    _, system = recording.finish()
    player.stop()
    late.stop()
    found = heard(system)
    print(f"      sound from and to: {found}")
    lengths = [end - start for start, end in found[:3]]
    pauses = [after[0] - before[0] for before, after in zip(found[:2], found[1:3], strict=True)]
    expect("bursts and one after the suspension", len(found), len(found) == 4)
    expect("burst lengths, 1 s", lengths, all(abs(x - 1) < 0.05 for x in lengths))
    expect("from burst to burst, 3 s", pauses, all(abs(x - 3) < 0.05 for x in pauses))
    expect("start after the suspension, from 11.5 s", found[-1][0], 11.5 < found[-1][0] < 12)
    silence = system[int((found[0][1] + 0.05) * RATE) : int((found[1][0] - 0.05) * RATE)]
    expect("loudest sample in a pause", np.abs(silence).max(), np.abs(silence).max() < 1e-3)


def app_restarts() -> None:
    player = Player("alpha", tone(440, 0.4, 20))
    time.sleep(1.5)
    recording = Recording("none", "app:alpha", 12)
    recording.wait_until(2)
    player.stop()
    started = []
    for begin, end in ((3, 4.5), (9, 12)):
        recording.wait_until(begin)
        player = Player("alpha", tone(440, 0.4, 20))
        started.append(player.started - recording.started)
        recording.wait_until(end)
        player.stop()
    _, system = recording.finish()
    found = heard(system)
    print(f"      sound from and to: {found}")
    events = recording.events()
    expect("the app is heard three times", len(found), len(found) == 3)
    late = [round(start - begin, 2) for (start, _), begin in zip(found[1:], started, strict=True)]
    expect("s from the app's start to its sound", late, all(0 <= x < 0.7 for x in late))
    expect("only the long absence is reported", len(events), sum("中斷" in e for e in events) == 1)


def server_restarts() -> None:
    player = Player("alpha", noise(20), "speakers")
    recording = Recording("default", "output:default", 14)
    recording.wait_until(4)
    server("stop")
    player.stop()
    recording.wait_until(6)
    server("start", "devices")
    ready = time.monotonic() - recording.started
    recording.wait_until(9)
    players = [Player("alpha", tone(440, 0.4), "speakers"), Player("beta", tone(550, 0.3), "room")]
    mic, system = recording.finish()
    for player in players:
        player.stop()
    events = recording.events()
    print(f"      the server was gone from 4 s to {ready:.2f} s")
    before = float(np.std(system[2 * RATE : 3 * RATE]))
    expect("system sound before, played at 0.1", round(before, 4), abs(before - 0.0565) < 0.01)
    expect("silence in between", heard(system[int(4.3 * RATE) : 9 * RATE]), True)
    after = level(system, 440, 11.5, 13.5), level(mic, 550, 11.5, 13.5)
    expect("system and microphone after", after, abs(after[0] - 0.4) < 0.02 and after[1] > 0.28)
    for track in ("麥克風", "系統聲音"):
        lost = any(f"{track}中斷" in event for event in events)
        back = f"{track}接上" in "".join(events).split("中斷", 1)[-1]
        expect(f"{track} was reported lost and back", (lost, back), lost and back)


def devices_change() -> None:
    players = [
        Player("alpha", tone(440, 0.4), "speakers"),
        Player("beta", tone(550, 0.3), "headset"),
    ]
    time.sleep(1.5)
    recording = Recording("none", "output:default", 8)
    recording.wait_until(4)
    pactl("set-default-sink", "headset")
    _, system = recording.finish()
    recording.events()
    pactl("set-default-sink", "speakers")
    first, second = level(system, 440, 1.5, 3.5), level(system, 550, 5.5, 7.5)
    expect("the default output before", round(first, 4), abs(first - 0.4) < 0.01)
    expect("the new default output", round(second, 4), abs(second - 0.3) < 0.01)
    absent = level(system, 550, 1.5, 3.5)
    expect("the new one before it was the default", absent, absent < 1e-3)
    for player in players:
        player.stop()

    usb = ("load-module", "module-remap-source", "master=headset.monitor", "source_name=usb")
    module = pactl(*usb)
    players = [Player("gamma", tone(550, 0.3), "headset"), Player("delta", tone(700, 0.2), "room")]
    time.sleep(1)
    recording = Recording("usb", "none", 12)
    recording.wait_until(3)
    pactl("unload-module", module)
    recording.wait_until(7)
    module = pactl(*usb)
    mic, _ = recording.finish()
    recording.events()
    for player in players:
        player.stop()
    pactl("unload-module", module)
    parts = level(mic, 550, 1.5, 2.8), level(mic, 700, 4.5, 6.8), level(mic, 550, 9, 11.5)
    played = zip(parts, (0.3, 0.2, 0.3), strict=True)
    expect(
        "chosen, default and chosen microphone", parts, all(abs(p - q) < 0.02 for p, q in played)
    )


def app_moves() -> None:
    player = Player("alpha", tone(440, 0.4), "speakers")
    time.sleep(1.5)
    recording = Recording("none", "app:alpha", 7)
    recording.wait_until(3)
    stream = pactl("list", "short", "sink-inputs").split()[0]
    pactl("move-sink-input", stream, "headset")
    _, system = recording.finish()
    player.stop()
    before, after = level(system, 440, 1.5, 2.8), level(system, 440, 5, 6.5)
    print(f"      sound from and to: {heard(system)}")
    expect("the app before and after", (before, after), abs(before - after) < 0.02 and after > 0.38)


SCENARIOS = {
    name.__name__: name
    for name in (
        lists,
        one_app,
        whole_output,
        alignment,
        gaps,
        app_restarts,
        app_moves,
        devices_change,
        server_restarts,
    )
}

for chosen in sys.argv[2:] or SCENARIOS:
    print(chosen)
    with LowLatency():
        SCENARIOS[chosen]()
shutil.rmtree(WORK)
print(f"{len(failures)} failed: {', '.join(failures)}" if failures else "all passed")
sys.exit(bool(failures))
