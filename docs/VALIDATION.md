# Validation report

Local checks used Windows 11 build 22631, AMD Ryzen 7 7840HS, Python 3.14.0, NumPy 2.5.5, SciPy 1.18.1, PySide6 6.12.1 and SoundFile 0.14.0. The Windows CI matrix uses a separate Python and runner image to catch packaging mismatches.

The independent Windows CI run passed native compilation, 13 tests, the research runner, installer packaging and the frozen application smoke check. [GitHub Actions run](https://github.com/SHTG1itch/Auralis/actions/runs/47747751467)

## Headphone fitting

All three measured examples are SBAF samples from the pinned CC BY 4.0 catalog. The comparison uses the matching SBAF compensated target and weighted RMS over their common 20 Hz–20 kHz band. Results describe predicted response at the fixture.

| Reference | Bypass | Octave baseline | Auralis PEQ | Residual-only ablation | Imported AutoEq |
| --- | ---: | ---: | ---: | ---: | ---: |
| HD 600 | 2.30 dB | 1.74 dB | 0.94 dB | 0.90 dB | 2.04 dB |
| Clear Mg | 2.40 dB | 1.58 dB | 0.97 dB | 0.89 dB | 1.04 dB |
| Aeolus | 3.58 dB | 1.55 dB | 0.96 dB | 0.71 dB | 0.94 dB |
| Synthetic broad deviation | 4.13 dB | 1.02 dB | 0.36 dB | 0.12 dB | — |
| Synthetic narrow null | 0.62 dB | 0.59 dB | 0.51 dB | 0.38 dB | — |

The AutoEq comparison used its upstream PEQ optimizer at revision `7ae0f56d53074872b028649617a22bbb4232feb7`, the same aligned desired responses, and six bells bounded to −12/+6 dB and Q 0.3–6. The underlying objectives differ. Auralis scored lower on the HD 600 and Clear Mg samples, and AutoEq scored lower on the Aeolus sample. Removing regularization lowers the metric at the expense of the design's penalties on boosts and roughness. The narrow-null fixture retains residual error by design. [Upstream optimizer](https://github.com/jaakkopasanen/AutoEq/blob/7ae0f56d53074872b028649617a22bbb4232feb7/autoeq/peq.py)

## Room and preference experiments

- The synthetic sweep recovered a known 250.00 ms arrival and relative echo amplitudes within 0.0011 of the fixture. Conservative EQ reduced modeled three-seat error from 3.51 to 1.98 dB RMS.
- In the example room, grid, differential evolution and local refinement improved the placement objective. The best modeled score fell from 2.16 to 0.60. The objective combines frequency error, seat variance, dips and early reflections.
- The largest tested FDTD mode at about 536 Hz was predicted about 0.62% low on the coarse 40 × 32 grid. The notebook compares this against the refined mesh and the lower modes.
- The bounded FIR inverse on a mixed-phase fixture reached 2.45 dB RMS versus 1.89 dB for PEQ and 5.31 dB in bypass. Its causal shift was 16 ms and its 256-sample block was 5.33 ms at 48 kHz. Partitioned convolution matched the full FFT reference to within `4e-15` absolute sample error in this run.
- The simulated noisy listener's model matched 12 of 16 held-out choices, compared with 50% from the majority baseline and 34.4% from the fixed-target baseline with ties credited as half. The random listener scored 43.8%, below both baselines for that seed. Model curvature alone does not establish consistent preferences.

Reproduce the numerical results with `python -m research.experiments` or the [research notebook](../research/auralis-lab.ipynb). Add `--autoeq-checkout` with a locally available pinned checkout, Matplotlib and `tabulate` to run the optional AutoEq comparison. The sources and repeatable fixture data are in [Engineering](ENGINEERING.md) and [research fixtures](../research/fixtures/).

## Windows hardware checks

| Check | Evidence |
| --- | --- |
| Enumerate active endpoints | Eight active endpoints across a built-in HDMI output, Realtek speakers, USB headset, virtual cable pairs and microphone inputs. Windows notification registration succeeded. |
| Local WAV | 44,100 frames of a 44.1 kHz silent WAV delivered to the built-in HDMI output in shared mode. Zero underruns. |
| Local FLAC | 48,000 frames of a 48 kHz silent FLAC delivered to the USB headset at a 96 kHz endpoint mix rate. Zero underruns. |
| Virtual input to physical output | Auralis read its own generated test signal from the virtual cable and delivered 90,240 frames to the built-in output at −80 dB volume. Zero underruns in this short probe. |
| Native DSP | Compared impulse response against SciPy. Checked exact settled float bypass, linked-guard stress, delay, and stability across tested rates. |
| Packaged application | Extracted the MSI cabinet with WiX, matched all 378 file hashes to the frozen distribution, and launched the extracted app with all seven screens and eight detected endpoints. The local Windows Installer service rejected administrative extraction under the test permissions. |
| Route recovery | Deliberately passed a missing endpoint into the running desktop with silent playback. The source resumed at frame 15,840 on the USB output with its saved preset and zero reported underruns. The endpoint disappearance was simulated. |
| Hardware still needed | Bluetooth transitions and ANC/vendor EQ modes, calibrated microphone and physical before/after remeasurement, and physical unplug recovery across devices. |

## Audio runtime

The 30-minute test used a paced synthetic signal and ten filters on the installed VB-Audio Virtual Cable render endpoint at 48 kHz. The workstation was also building and testing the app during parts of the run. Reproduce it with `python -m scripts.benchmark_audio --seconds 1800`.

| Metric | Result |
| --- | ---: |
| Duration | 1,800.01 s |
| Delivered stereo frames | 86,400,960 |
| Render work p50 / p95 | ≤40 µs / ≤40 µs |
| Maximum render work | 410 µs |
| Summed render work / elapsed time | 0.262% |
| Test process peak working set | 37.5 MiB |
| Underruns / limiter frames | 0 / 0 |

The virtual driver reported zero stream latency. End-to-end device latency needs an independent timing measurement. [Raw benchmark result](../research/results/wasapi-48k-30min.json)

The Windows process-time counter reported near-zero CPU time despite the measured render work. A separate 60-second run measured 975.4 process cycles per delivered stereo frame with `QueryProcessCycleTime`, 40 µs p95 render work and zero underruns. CPU cycles include the benchmark feeder and native render thread. Cycle-to-time conversion varies with CPU frequency. [Raw cycle cross-check](../research/results/wasapi-48k-60s-cycles.json)

In a separate source-run desktop probe, the peak working set reached about 78 MiB at startup and 133 MiB after the first EQ fit loaded the numerical optimizer. These readings include Python, Qt and the numerical libraries.
