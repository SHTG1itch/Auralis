"""Paced WASAPI render benchmark. Virtual destinations keep the test inaudible."""

import argparse
import ctypes as c
import json
import platform
import time

import numpy as np

from auralis import __version__
from auralis.audio import Stream, configuration, enumerate_endpoints
from auralis.dsp import Filter
from auralis.profiles import Preset


def peak_working_set():
    # PROCESS_MEMORY_COUNTERS contains one DWORD pair then eight SIZE_T fields.
    class Counters(c.Structure):
        _fields_ = [("cb", c.c_ulong), ("page_faults", c.c_ulong), ("sizes", c.c_size_t * 8)]

    process = c.windll.kernel32.GetCurrentProcess()
    counters = Counters()
    counters.cb = c.sizeof(counters)
    success = c.windll.psapi.GetProcessMemoryInfo(c.c_void_p(process), c.byref(counters), counters.cb)
    return counters.sizes[0] if success else None


def process_cycles():
    value = c.c_ulonglong()
    process = c.windll.kernel32.GetCurrentProcess()
    success = c.windll.kernel32.QueryProcessCycleTime(c.c_void_p(process), c.byref(value))
    return value.value if success else None


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--output", default="CABLE Input (VB-Audio Virtual Cable)")
    args.add_argument("--seconds", type=float, default=1800)
    opts = args.parse_args()
    if not 1 <= opts.seconds <= 7200:
        args.error("duration must be 1–7200 seconds")
    endpoint = next((e for e in enumerate_endpoints() if not e.capture and e.label == opts.output), None)
    if endpoint is None:
        args.error("specified render endpoint is unavailable")
    rate = 48000
    rng = np.random.default_rng(240)
    feed = rng.uniform(-0.2, 0.2, (480, 2)).astype(np.float32)
    filters = tuple(Filter(float(f), 1.5, float(gain)) for f, gain in
                    zip(np.geomspace(32, 12500, 10), (5, -8, 4, -5, 6, -6, 4, -4, 6, -10)))
    config = configuration(Preset("Benchmark", filters), rate, -30)
    with Stream(endpoint.id, rate, config) as render:
        for _ in range(6):
            render.write(feed)
        start, cpu, cycles = time.perf_counter(), time.process_time(), process_cycles()
        render.start()
        while time.perf_counter() - start < opts.seconds:
            stats = render.metrics()
            if stats.queued < 2880:
                render.write(feed)
            else:
                time.sleep(0.0035)
        render.finish()
        end = time.perf_counter()
        stats = render.metrics()
        wall = end - start
        last_cycles = process_cycles()
        print(json.dumps({
            "auralis_version": __version__, "platform": platform.platform(), "processor": platform.processor(),
            "endpoint": endpoint.label, "rate_hz": rate, "filters": len(filters), "seed": 240,
            "elapsed_s": round(wall, 2), "render_callbacks": stats.callbacks,
            "p50_processing_us_upper_bound": stats.percentile_us(.50),
            "p95_processing_us_upper_bound": stats.percentile_us(.95), "max_processing_us": stats.max_us,
            "render_processing_percent_one_core": round(stats.total_us / (wall * 10000), 3),
            "process_cpu_percent_one_core": round((time.process_time() - cpu) / wall * 100, 3),
            "process_cycles_per_delivered_frame": (round((last_cycles - cycles) / stats.frames, 1)
                                                   if cycles is not None and last_cycles is not None and stats.frames else None),
            "process_peak_working_set_bytes": peak_working_set(), "underruns": stats.underruns,
            "limiter_frames": stats.clipped, "stream_latency_ms_reported": stats.latency_ms,
            "frames_delivered": stats.frames,
        }, indent=2))


if __name__ == "__main__":
    main()
