# Auralis implementation plan

Auralis starts as an offline Windows desktop app. The first listening workflow takes a confirmed device and compatible reference curves through to safe, audible local playback. Room calibration and preference learning then build on the same filters and profile store.

## 1. Curves and reference DSP

- Define versioned measurement, target and preset formats. Record the rig, compensation convention, mode, uncertainty and source hash. Keep user data in local SQLite and expose CSV and JSON import/export.
- Keep example curves explicitly synthetic. Audit AutoEq and the original measurement and target licenses independently before bundling data. Offer the Sony WH-1000XM4 as a confirmation candidate when appropriate, with mode and vendor EQ recorded by the listener.
- Implement and validate RBJ bells and shelves, stable SOS cascades, deterministic bounded PEQ fitting and an octave-filter baseline. Plot the reference, target, predicted response and signed errors. Report RMS, per-band deviations, overlap and uncertainty.

```text
validate curve units, rig, compensation, mode, provenance, and usable overlap
grid = log spaced frequencies inside both curves and the DSP band
weights = reliability of each observed band and measurement
offset = weighted mean(target - reference in the alignment band)
desired = target - (reference + offset)
for each deterministic starting point:
    fit centers, Q and gains to the complex cascade response
    penalize boosts, excess gain and sharp changes
keep the best stable fit, including the octave and bypass baselines
predict the response and bound the combined peak before playback
```

## 2. Windows playback and desktop workflow

- Audit the existing ModAudio project before reusing code. Keep spatial processing optional. Use Qt Widgets for the desktop and keep curve fitting, file decoding and measurement analysis off the audio thread.
- Enumerate MMDevice endpoints, track default roles and notifications, and require confirmation for new matches. Restore profiles by stable endpoint ID and known settings. Treat a wired DAC as the endpoint and let the listener identify the attached headphones.
- Start with streamed local WAV and FLAC. Use a native, event-driven WASAPI path with buffers and DSP state allocated before starting. Validate virtual routing with separate capture and render endpoints before offering it. Driver or APO installation requires approval and a separate validation effort.
- Build Home, Devices, Equalizer and Diagnostics first. Include a master bypass, preamp, peak/clipping and underrun indicators, sample rate and exact route status.

```text
endpoint event -> mute or ramp down -> resolve endpoint and approved profile
    -> negotiate format -> compile stable coefficients -> start with a ramp
on each native render event:
    pull at most the requested frames from the bounded input queue
    filter with the current snapshot, crossfade to the next when present
    apply the peak guard, publish meter counters, submit the frames
if the route disappears: retire the stream and re-resolve without stale state
```

## 3. Resonance

- Implement a room editor for geometry, materials, source/listener positions, temperature and units. Plot axial, tangential and oblique modes and their pressure fields. Add early image-source reflections and clearly distinguish Sabine estimates from measured decay.
- Import REW text responses and impulse WAV files. Offer an explicit low-level, cancellable sweep with a level check, countdown and per-speaker selection. Report relative response, arrival, noise, decay and measurement confidence. Keep derived measurements when saved and discard raw recordings by default.
- Score placement across seats, respecting bounds, symmetry and clearance. Compare grid search, differential evolution and local refinement. Use multi-position response data for conservative low-frequency correction and measured arrivals for timing.

```text
modes = enumerate integer triples with resonances under the selected limit
predict modal coupling and early arrivals for sources and seats
placement cost = mean seat error + seat variance + reflection penalties
for each measured speaker and seat:
    reconstruct impulse with a regularized inverse of the sweep
    extract arrival, noise floor, response and reliable decay range
fit bounded low-band correction to the aggregate and remeasure to verify
```

## 4. Preferences, validation and delivery

- Provide blind, randomized, level-matched A/B trials with local generated or user-owned audio. Support repeat, skip, indifferent, manual context labels and deletion. Fit regularized pairwise choices using smooth bass, warmth, presence and treble bases, and evaluate held-out repeats.
- Keep independent preferences usable offline. The optional Spotify connection stays gated on explicit approval and a current policy review.
- Reproduce numerical experiments on alignment, PEQ regularization, uncertainty, modal frequencies versus a 2D numerical solver, placement, sweep recovery, FIR inversion and preference learning. Compare baselines, record seeds and failures, and measure runtime with documented conditions.
- Verify filter stability, clipping, device recovery, storage deletion and offline startup. Package the desktop app and publish a Windows hardware matrix. Record calibrated microphone, Bluetooth, USB and virtual-route evidence when the required equipment and route are available.

```text
shuffle A and B and match their level using the same excerpt
store the explicit outcome and feature difference locally
fit regularized logistic regression to training trials
evaluate repeat trials against fixed and simple baselines
apply the learned target shape only when requested for the chosen context
```

## Research starting points

- [W3C Audio EQ Cookbook](https://www.w3.org/TR/audio-eq-cookbook/)
- [Microsoft WASAPI documentation](https://learn.microsoft.com/en-us/windows/win32/coreaudio/wasapi)
- [AutoEq source and measurement inventory](https://github.com/jaakkopasanen/AutoEq)
- [ModAudio source](https://github.com/SHTG1itch/ModAudio)
- [Spotify Developer Policy](https://developer.spotify.com/policy)
