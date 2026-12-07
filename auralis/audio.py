"""Windows endpoint discovery and streaming control outside the audio thread."""

from contextlib import ExitStack
import ctypes as c
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sys
import threading
from time import monotonic

import numpy as np
import soundfile as sf

from .dsp import MAX_FILTERS
from .profiles import Preset


class AudioError(RuntimeError):
    pass


class Endpoint(c.Structure):
    _fields_ = [
        ("id", c.c_wchar * 520), ("label", c.c_wchar * 256), ("container", c.c_wchar * 40),
        ("instance", c.c_wchar * 256), ("transport", c.c_wchar * 24), ("rate", c.c_uint),
        ("channels", c.c_uint), ("roles", c.c_uint), ("capture", c.c_uint),
    ]

    @property
    def description(self):
        rate = f"{self.rate / 1000:g} kHz" if self.rate else "Unknown rate"
        return f"{self.label or 'Unnamed endpoint'} · {self.transport or 'Unknown'} · {rate}"


class Config(c.Structure):
    _fields_ = [("sos", (c.c_double * 6) * MAX_FILTERS), ("gain", c.c_float), ("width", c.c_float),
                ("count", c.c_uint), ("delays", c.c_uint * 2), ("guard", c.c_uint)]


class Metrics(c.Structure):
    _fields_ = [("peak", c.c_float), ("latency_ms", c.c_float), ("underruns", c.c_uint),
                ("clipped", c.c_uint), ("callbacks", c.c_uint), ("last_us", c.c_uint),
                ("max_us", c.c_uint), ("queued", c.c_uint), ("started", c.c_uint),
                ("drained", c.c_uint), ("status", c.c_int32), ("total_us", c.c_uint64),
                ("frames", c.c_uint64), ("histogram", c.c_uint * 12)]

    def percentile_us(self, fraction):
        total = sum(self.histogram)
        cumulative = 0
        for bound, count in zip((10, 20, 40, 80, 160, 320, 640, 1250, 2500, 5000, 10000,
                                 self.max_us), self.histogram):
            cumulative += count
            if total and cumulative >= total * fraction:
                return bound
        return 0


@lru_cache
def library():
    path = Path(__file__).with_name("auralis_audio.dll")
    if sys.platform != "win32" or not path.is_file():
        raise AudioError("Windows audio engine unavailable. Build it with scripts/build-audio.ps1.")
    try:
        dll = c.CDLL(str(path))
    except OSError as error:
        raise AudioError(f"Unable to load the Windows audio engine: {error}") from error
    ptr, uint, integer = c.c_void_p, c.c_uint, c.c_int
    signatures = {
        "audio_endpoints": (integer, c.POINTER(Endpoint), uint), "audio_watch": (ptr,),
        "audio_generation": (uint, ptr), "audio_unwatch": (None, ptr),
        "audio_open": (ptr, c.c_wchar_p, uint, uint, c.POINTER(Config), c.POINTER(c.c_int32)),
        "audio_start": (None, ptr), "audio_close": (None, ptr), "audio_finish": (None, ptr),
        "audio_write": (uint, ptr, ptr, uint), "audio_read": (uint, ptr, ptr, uint),
        "audio_update": (integer, ptr, c.POINTER(Config)),
        "audio_metrics": (None, ptr, c.POINTER(Metrics)),
        "audio_process": (integer, c.POINTER(Config), uint, ptr, uint),
    }
    for name, (result, *args) in signatures.items():
        method = getattr(dll, name)
        method.restype, method.argtypes = result, args
    return dll


def enumerate_endpoints():
    records = (Endpoint * 128)()
    count = library().audio_endpoints(records, len(records))
    if count < 0:
        raise AudioError("Windows endpoint enumeration failed")
    return list(records[:count])


class EndpointWatch:
    def __init__(self):
        self.handle = library().audio_watch()
        self.generation = -1

    def changed(self):
        if not self.handle:
            return True
        generation = library().audio_generation(self.handle)
        changed, self.generation = generation != self.generation, generation
        return changed

    def close(self):
        if self.handle:
            library().audio_unwatch(self.handle)
            self.handle = None


def configuration(preset: Preset, rate, volume_db, bypass=False):
    if not -80 <= volume_db <= 0:
        raise ValueError("Volume outside supported range")
    data = Config()
    data.gain = 10 ** (volume_db / 20)
    if not bypass:
        sos, preamp = preset.pipeline(rate)
        data.gain *= 10 ** (preamp / 20)
        data.count = len(sos)
        data.width = preset.spatial
        data.delays[:] = [round(rate * delay / 1000) for delay in preset.delay_ms]
        data.guard = 1
        for index, row in enumerate(sos):
            data.sos[index][:] = row
    return data


def process_preview(samples, preset, rate, volume_db=0, bypass=False):
    signal = _stereo(samples).copy()
    config = configuration(preset, rate, volume_db, bypass)
    if library().audio_process(c.byref(config), rate, signal.ctypes.data, len(signal)) != 0:
        raise AudioError("Native DSP preview failed")
    return signal


class Stream:
    def __init__(self, endpoint, rate, setup, capture=False):
        self.dll = library()
        error = c.c_int32()
        self.handle = self.dll.audio_open(endpoint, rate, capture, c.byref(setup), c.byref(error))
        if not self.handle:
            raise AudioError(f"Could not open WASAPI endpoint (0x{error.value & 0xffffffff:08X})")

    def start(self):
        self.dll.audio_start(self.handle)

    def write(self, data):
        return self.dll.audio_write(self.handle, data.ctypes.data, len(data))

    def read(self, data):
        return self.dll.audio_read(self.handle, data.ctypes.data, len(data))

    def finish(self):
        self.dll.audio_finish(self.handle)

    def metrics(self):
        data = Metrics()
        self.dll.audio_metrics(self.handle, c.byref(data))
        if data.status < 0:
            raise AudioError(f"WASAPI stream disconnected (0x{data.status & 0xffffffff:08X})")
        return data

    def update(self, config):
        result = self.dll.audio_update(self.handle, c.byref(config))
        if result < 0:
            raise AudioError("Native DSP rejected the configuration")
        return bool(result)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.dll.audio_close(self.handle)
        self.handle = None


def _stereo(samples):
    data = np.asarray(samples, dtype=np.float32)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or data.shape[1] not in (1, 2):
        raise ValueError("Use a mono or stereo WAV/FLAC file")
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    return np.ascontiguousarray(data)


class AdaptiveBridge:
    """Clock-drift correction for an explicitly selected independent capture device."""

    def __init__(self, target_frames):
        self.target = target_frames
        self.last = None
        self.phase = 0.0
        self.correction = 0.0

    def convert(self, chunk, queued):
        if not len(chunk):
            return chunk
        self.last = chunk[0] if self.last is None else self.last
        data = np.vstack((self.last, chunk))
        self.last = chunk[-1].copy()
        error = (queued - self.target) / max(self.target, 1)
        self.correction = 0.98 * self.correction + 0.02 * np.clip(0.001 * error, -0.001, 0.001)
        step = 1 + self.correction
        positions = np.arange(self.phase, len(chunk), step)
        self.phase = max(0.0, self.phase + len(positions) * step - len(chunk))
        indexes = positions.astype(np.intp)
        frac = (positions - indexes)[:, None]
        return np.ascontiguousarray(data[indexes] + frac * (data[indexes + 1] - data[indexes]), dtype=np.float32)


@dataclass(frozen=True)
class Source:
    path: Path | None = None
    samples: np.ndarray | None = None
    rate: int = 48_000
    capture: str | None = None
    frame: int = 0


class Player:
    """One worker owns native stream lifetimes. UI changes are atomic intents."""

    def __init__(self, endpoint, source, preset, volume_db, bypass):
        self.endpoint, self.source = endpoint, source
        self.intent = (preset, volume_db, bypass)
        self.stop = threading.Event()
        self.metrics = Metrics()
        self.state = "Resolving"
        self.error = ""
        self.rate = source.rate
        self.thread = threading.Thread(target=self._run, name="Auralis audio control", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()

    def _run(self):
        try:
            self._stream()
        except (AudioError, OSError, ValueError, RuntimeError) as error:
            self.error = str(error)
        finally:
            self.state = "Recovering" if self.error else "Idle"

    def _stream(self):
        with ExitStack() as stack:
            source = self.source
            file = stack.enter_context(sf.SoundFile(source.path)) if source.path else None
            if file and (file.channels not in (1, 2) or file.format not in {"WAV", "WAVEX", "FLAC"}):
                raise ValueError("Use a mono or stereo WAV/FLAC file")
            self.rate = file.samplerate if file else source.rate
            rate = self.rate
            cursor = source.frame
            if file:
                file.seek(min(cursor, len(file)))
            elif source.samples is None and not source.capture:
                raise ValueError("No audio source selected")
            requested = self.intent
            render = stack.enter_context(Stream(self.endpoint, rate, configuration(requested[0], rate, *requested[1:])))
            capture = None
            goal = min(rate // 10, 16_384)
            block = min(2048, max(256, goal // 3))
            if source.capture:
                capture = stack.enter_context(Stream(source.capture, rate, configuration(Preset(), rate, -18, True), True))
                capture.start()
                buffer = np.empty((block, 2), np.float32)
                bridge = AdaptiveBridge(goal)
            started = False
            eof = False
            pending = np.empty((0, 2), dtype=np.float32)
            start = monotonic()
            self.state = "Ready"
            while not self.stop.is_set():
                if self.intent is not requested:
                    intent = self.intent
                    if render.update(configuration(intent[0], rate, *intent[1:])):
                        requested = intent
                self.metrics = stats = render.metrics()
                if stats.drained:
                    return
                if stats.queued < goal and not eof:
                    if not len(pending):
                        if file:
                            pending = _stereo(file.read(block, dtype="float32", always_2d=True))
                        elif capture:
                            capture.metrics()
                            pending = bridge.convert(buffer[:capture.read(buffer)], stats.queued)
                        else:
                            pending = _stereo(source.samples[cursor:cursor + block])
                            cursor += len(pending)
                        if not len(pending) and not capture:
                            render.finish()
                            eof = True
                    if len(pending):
                        pending = pending[render.write(pending):]
                        continue
                if not started and (stats.queued >= goal or eof):
                    render.start()
                    started = True
                    self.state = "Running"
                if capture and not started and monotonic() - start > 4:
                    raise AudioError("No audio arrived from the selected virtual input")
                self.stop.wait(min(0.01, block / rate / 3))


def record_sweep(render_id, capture_id, signal, rate, stop, on_status, volume_db):
    """Record a short explicit test, returning in-memory stereo samples only."""
    setup = configuration(Preset(), rate, volume_db, True)
    source = _stereo(signal)
    capture_buffer = np.empty((1024, 2), dtype=np.float32)
    recorded = np.empty((len(source) + 3 * rate, 2), dtype=np.float32)
    read = sent = 0
    with Stream(capture_id, rate, setup, True) as mic, Stream(render_id, rate, setup) as speaker:
        mic.start()
        on_status("Recording pre-roll")
        end = monotonic() + len(recorded) / rate + 2
        playing = False
        while not stop.is_set() and monotonic() < end:
            mic_stats = mic.metrics()
            stats = speaker.metrics()
            if mic_stats.underruns or stats.underruns:
                raise AudioError("Sweep interrupted by an audio buffer discontinuity; repeat the measurement")
            count = min(mic.read(capture_buffer), len(recorded) - read)
            recorded[read:read + count] = capture_buffer[:count]
            read += count
            if read >= len(recorded):
                break
            if read >= rate // 4 and sent < len(source) and stats.queued < rate // 12:
                sent += speaker.write(source[sent:sent + 2048])
                if not playing and sent >= min(len(source), rate // 12):
                    speaker.start()
                    playing = True
                    on_status("Playing sweep and measuring")
                if sent >= len(source):
                    speaker.finish()
            stop.wait(0.003)
        if stop.is_set():
            raise AudioError("Measurement cancelled")
        if sent != len(source) or read < len(source) + rate // 4:
            raise AudioError("Incomplete microphone capture")
    return recorded[:read]
