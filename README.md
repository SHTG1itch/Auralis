# Auralis

Auralis is an offline Windows desktop app for headphone EQ, speaker and room calibration, and blind listening trials. It plays local WAV and FLAC through its own equalizer and can use an existing virtual audio cable for permitted sources.

## Start listening

Use the **Auralis Windows x64** installer from a successful [Windows validation run](https://github.com/SHTG1itch/Auralis/actions/workflows/windows.yml). Extract the workflow artifact and open `Auralis-0.1.0-x64.msi`. The offline installer uses Windows Installer and adds Auralis to the Start menu. Development builds are unsigned.

1. Open **Devices** and select an output. Review the detected transport and sample rate. Confirm the actual headphone model and settings, especially when Windows only identifies the jack or DAC.
2. In **Equalizer**, review a bundled reference or import your own measurement and a compatible target. Fit the correction, compare the response curves, and choose **Save and enable**. The simulated headphone demo previews the workflow without using a real headphone reference.
3. Open a local WAV or FLAC, start at the default volume, and use **Bypass** to compare. A stored preset follows its confirmed endpoint. Choose **Follow Windows multimedia default** to follow system route changes.
4. Open **Resonance** to map ideal room modes, evaluate placements, and import REW or record a low-level speaker sweep. Select saved responses from several seats to fit low-frequency EQ. Use a measurement mic and a common timing reference when setting per-speaker delay.
5. Open **Preferences** for randomized, level-matched comparisons using a generated signal or your own local music. Choices stay on your device. You can apply or clear the tone learned from a listening context.

The bundled catalog covers the **Sennheiser HD 600**, **Focal Clear Mg**, and **ZMF Aeolus** in wired/passive mode. It includes the SBAF compensated neutral baseline and an Auralis bass/treble target in the same convention. Other headphones and IEMs, including Sony models, use imported reference and target data. [Provenance and licenses](docs/DATA_AND_LICENSES.md)

## Status

| Available | Experimental | Planned or gated |
| --- | --- | --- |
| Windows endpoints, WAV/FLAC, PEQ, headroom, bypass, samples from a licensed catalog, portable presets, offline profile storage | Virtual cable drift correction, recorded sweeps, model-based placement, stereo widening and local preference estimates | Calibrated physical before/after validation across hardware, wider catalog, FIR playback, binaural HRTF and additional operating systems |

Spotify is disabled. The app keeps independently entered listening notes and blind trial results locally. [Local data](docs/PRIVACY.md)

## Build and validate

Use Windows x64, Python 3.11–3.14 and Visual Studio Build Tools with **Desktop development with C++**. The installer build also uses the .NET 8 SDK.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\scripts\build-audio.ps1
.\.venv\Scripts\python.exe -m auralis.desktop
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m research.experiments
```

```powershell
.\.venv\Scripts\python.exe -m pip install "PyInstaller>=6.15,<7"
dotnet tool install wix --version 5.0.2 --tool-path build\wix
.\scripts\package.ps1
```

Read the [engineering notes](docs/ENGINEERING.md), [research notebook](research/auralis-lab.ipynb), and [validation report](docs/VALIDATION.md) for methods, versioned sources and equipment coverage.
