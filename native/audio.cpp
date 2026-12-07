// Windows Core Audio IO and bounded real-time DSP. The Python control thread owns each stream.
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <avrt.h>
#include <cfgmgr32.h>
#include <initguid.h>
#include <functiondiscoverykeys_devpkey.h>
#include <wrl/client.h>
#include <immintrin.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cwchar>
#include <cwctype>
#include <memory>
#include <new>
#include <thread>

using Microsoft::WRL::ComPtr;
#define API extern "C" __declspec(dllexport)

namespace {
constexpr unsigned channels = 2, bands = 24, delay_frames = 11521, ring_frames = 65536;
constexpr float ceiling = 0.999f;
static_assert(std::atomic<unsigned>::is_always_lock_free && std::atomic<float>::is_always_lock_free
              && std::atomic<uint64_t>::is_always_lock_free);

struct Handle {
    HANDLE value;
    ~Handle() { if (value) CloseHandle(value); }
};
struct Com {
    HRESULT result = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    ~Com() { if (SUCCEEDED(result)) CoUninitialize(); }
};
HRESULT enumerator(ComPtr<IMMDeviceEnumerator>& device) {
    return CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_INPROC_SERVER,
                            IID_PPV_ARGS(&device));
}

struct Endpoint {
    wchar_t id[520], label[256], container[40], instance[256], transport[24];
    unsigned rate, channels, roles, capture;
};
template<size_t N> void property(IPropertyStore* store, REFPROPERTYKEY key, wchar_t (&out)[N]) {
    PROPVARIANT value{};
    if (store && SUCCEEDED(store->GetValue(key, &value)) && value.vt == VT_LPWSTR && value.pwszVal)
        wcsncpy_s(out, value.pwszVal, _TRUNCATE);
    PropVariantClear(&value);
}

const wchar_t* bus_type(wchar_t (&instance)[256], const wchar_t* endpoint) {
    DEVINST node{};
    wchar_t id[MAX_DEVICE_ID_LEN]{};
    wcsncpy_s(id, instance, _TRUNCATE);
    if (!id[0]) swprintf_s(id, L"SWD\\MMDEVAPI\\%ls", endpoint);
    if (CM_Locate_DevNodeW(&node, id, CM_LOCATE_DEVNODE_NORMAL) != CR_SUCCESS) return L"Unknown";
    if (!instance[0]) wcsncpy_s(instance, id, _TRUNCATE);
    for (int i = 0; i < 8 && CM_Get_Device_IDW(node, id, MAX_DEVICE_ID_LEN, 0) == CR_SUCCESS; ++i) {
        if (_wcsnicmp(id, L"BTH", 3) == 0) return L"Bluetooth";
        if (_wcsnicmp(id, L"USB\\", 4) == 0) return L"USB";
        if (_wcsnicmp(id, L"HDAUDIO\\", 8) == 0) return L"Built-in audio";
        if (_wcsnicmp(id, L"ROOT\\MEDIA\\", 11) == 0) return L"Software audio";
        DEVINST parent{};
        if (CM_Get_Parent(&parent, node, 0) != CR_SUCCESS) break;
        node = parent;
    }
    return L"Unknown";
}

class Notifications final : public IMMNotificationClient {
    std::atomic<ULONG> refs{1};
public:
    std::atomic<unsigned> events{0};
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID type, void** result) override {
        if (!result) return E_POINTER;
        *result = nullptr;
        if (type != __uuidof(IUnknown) && type != __uuidof(IMMNotificationClient)) return E_NOINTERFACE;
        *result = static_cast<IMMNotificationClient*>(this);
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++refs; }
    ULONG STDMETHODCALLTYPE Release() override {
        ULONG count = --refs;
        if (!count) delete this;
        return count;
    }
    HRESULT STDMETHODCALLTYPE OnDeviceStateChanged(LPCWSTR, DWORD) override { ++events; return S_OK; }
    HRESULT STDMETHODCALLTYPE OnDeviceAdded(LPCWSTR) override { ++events; return S_OK; }
    HRESULT STDMETHODCALLTYPE OnDeviceRemoved(LPCWSTR) override { ++events; return S_OK; }
    HRESULT STDMETHODCALLTYPE OnDefaultDeviceChanged(EDataFlow, ERole, LPCWSTR) override { ++events; return S_OK; }
    HRESULT STDMETHODCALLTYPE OnPropertyValueChanged(LPCWSTR, const PROPERTYKEY) override { ++events; return S_OK; }
};

struct Watch {
    Com com;
    ComPtr<IMMDeviceEnumerator> devices;
    ComPtr<Notifications> notifications;
    bool registered = false;
    ~Watch() { if (registered) devices->UnregisterEndpointNotificationCallback(notifications.Get()); }
};

struct Ring {
    alignas(64) std::atomic<unsigned> read{0};
    alignas(64) std::atomic<unsigned> write{0};
    float samples[ring_frames][channels]{};
    unsigned size() const { return write.load(std::memory_order_acquire) - read.load(std::memory_order_acquire); }
    unsigned push(const float* data, unsigned frames) {
        unsigned w = write.load(std::memory_order_relaxed);
        unsigned r = read.load(std::memory_order_acquire);
        frames = std::min(frames, ring_frames - (w - r));
        unsigned first = std::min(frames, ring_frames - (w % ring_frames));
        if (frames && data) {
            memcpy(samples[w % ring_frames], data, first * sizeof samples[0]);
            memcpy(samples, data + first * channels, (frames - first) * sizeof samples[0]);
        } else if (frames) {
            memset(samples[w % ring_frames], 0, first * sizeof samples[0]);
            memset(samples, 0, (frames - first) * sizeof samples[0]);
        }
        write.store(w + frames, std::memory_order_release);
        return frames;
    }
    unsigned pop(float* data, unsigned frames) {
        unsigned r = read.load(std::memory_order_relaxed);
        frames = std::min(frames, write.load(std::memory_order_acquire) - r);
        unsigned first = std::min(frames, ring_frames - (r % ring_frames));
        if (frames) {
            memcpy(data, samples[r % ring_frames], first * sizeof samples[0]);
            memcpy(data + first * channels, samples, (frames - first) * sizeof samples[0]);
        }
        read.store(r + frames, std::memory_order_release);
        return frames;
    }
};

struct Config {
    double sos[bands][6];
    float gain, width;
    unsigned count, delays[channels], guard;
};

bool valid(const Config& config) {
    if (config.count > bands || !std::isfinite(config.gain) || config.gain < 0 || config.gain > 1
        || !std::isfinite(config.width) || config.width < 0 || config.width > 0.25f
        || config.delays[0] >= delay_frames || config.delays[1] >= delay_frames) return false;
    for (unsigned i = 0; i < config.count; ++i) {
        const auto& coeff = config.sos[i];
        for (double value : coeff) if (!std::isfinite(value)) return false;
        double a1 = coeff[4], a2 = coeff[5];
        if (coeff[3] != 1 || std::abs(a2) >= 1 || 1 + a1 + a2 <= 0 || 1 - a1 + a2 <= 0) return false;
    }
    return true;
}

struct Processor {
    Config config{};
    double state[channels][bands][2]{};
    float delay[channels][delay_frames]{};
    unsigned cursor = 0, age = 0;
    explicit Processor(Config initial) { reset(initial); }
    void reset(const Config& next) {
        config = next;
        memset(state, 0, sizeof state);
        cursor = age = 0;
    }
    void frame(float* x) {
        for (unsigned c = 0; c < channels; ++c) {
            double y = config.gain * x[c];
            for (unsigned i = 0; i < config.count; ++i) {
                const auto& coeff = config.sos[i];
                auto& z = state[c][i];
                double output = coeff[0] * y + z[0];
                z[0] = coeff[1] * y - coeff[4] * output + z[1];
                z[1] = coeff[2] * y - coeff[5] * output;
                y = output;
            }
            x[c] = static_cast<float>(y);
        }
        const float side = 0.5f * config.width * (x[0] - x[1]);
        x[0] += side;
        x[1] -= side;
        if (config.delays[0] || config.delays[1]) {
            for (unsigned c = 0; c < channels; ++c) {
                unsigned lag = config.delays[c];
                delay[c][cursor] = x[c];
                x[c] = lag <= age ? delay[c][(cursor + delay_frames - lag) % delay_frames] : 0;
            }
            cursor = (cursor + 1) % delay_frames;
            age += age < delay_frames;
        }
    }
};

struct Metrics {
    float peak, latency_ms;
    unsigned underruns, clipped, callbacks, last_us, max_us, queued, started, drained;
    int32_t status;
    uint64_t total_us, frames;
    unsigned histogram[12];
};

constexpr unsigned limits[] = {10, 20, 40, 80, 160, 320, 640, 1250, 2500, 5000, 10000};

class Stream {
public:
    wchar_t endpoint[520]{};
    unsigned rate, direction, fade_frames;
    Ring ring;
    Handle stop{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
    Handle ready{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
    Handle launch{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
    std::atomic<int32_t> status{E_PENDING};
    std::atomic<bool> finished{false}, drained{false}, started{false};
    std::atomic<unsigned> underruns{0}, clipped{0}, callbacks{0}, last_us{0}, max_us{0};
    std::atomic<uint64_t> total_us{0}, frames{0};
    std::array<std::atomic<unsigned>, 12> histogram{};
    std::atomic<float> peak{0}, latency_ms{0};
    Config pending{};
    std::atomic<unsigned> mailbox{0};
    Processor processors[2];
    unsigned current = 0, transition = 0, warmup = 0;
    unsigned volume_ramp = 0, stop_ramp = 0;
    float guard_gain = 1;
    std::thread worker;

    Stream(const wchar_t* id, unsigned sample_rate, unsigned capture, Config config)
        : rate(sample_rate), direction(capture), fade_frames(sample_rate / 20), processors{Processor(config), Processor(config)} {
        if (id) wcsncpy_s(endpoint, id, _TRUNCATE);
    }
    ~Stream() {
        if (stop.value) SetEvent(stop.value);
        if (worker.joinable()) worker.join();
    }
    int update(const Config& config) {
        if (!valid(config)) return -1;
        unsigned free = 0;
        if (!mailbox.compare_exchange_strong(free, 1, std::memory_order_acquire)) return 0;
        pending = config;
        mailbox.store(2, std::memory_order_release);
        return 1;
    }
    void process(float* buffer, unsigned count) {
        unsigned next = 1 - current;
        if (!transition && mailbox.load(std::memory_order_acquire) == 2) {
            processors[next].reset(pending);
            warmup = std::max({pending.delays[0], pending.delays[1], rate / 50});
            mailbox.store(0, std::memory_order_release);
            transition = 1;
        }
        float maximum = 0;
        unsigned limited = 0;
        for (unsigned i = 0; i < count; ++i) {
            float *frame = buffer + i * channels;
            for (unsigned c = 0; c < channels; ++c)
                frame[c] = std::isfinite(frame[c]) ? std::clamp(frame[c], -1.0f, 1.0f) : 0.0f;
            float candidate[] = {frame[0], frame[1]};
            processors[current].frame(frame);
            bool guard = processors[current].config.guard != 0;
            if (transition) {
                processors[next].frame(candidate);
                if (warmup) --warmup;
                else {
                    float blend = transition / static_cast<float>(fade_frames);
                    for (unsigned c = 0; c < channels; ++c) frame[c] += blend * (candidate[c] - frame[c]);
                    guard = guard || processors[next].config.guard;
                    if (++transition > fade_frames) { current = next; transition = 0; }
                }
            }
            unsigned ramp_frames = rate / 50;
            volume_ramp += volume_ramp < ramp_frames;
            float ramp = volume_ramp / static_cast<float>(ramp_frames);
            if (stop_ramp) ramp *= std::max(0.0f, 1.0f - ++stop_ramp / static_cast<float>(ramp_frames));
            float sample_peak = std::max(std::abs(frame[0]), std::abs(frame[1])) * ramp;
            if (guard && sample_peak > ceiling) {
                guard_gain = std::min(guard_gain, ceiling / sample_peak);
                ++limited;
            } else guard_gain = std::min(1.0f, guard_gain + 20.0f / rate);
            for (unsigned c = 0; c < channels; ++c) {
                float value = frame[c] * ramp * (guard ? guard_gain : 1.0f);
                frame[c] = std::isfinite(value) ? std::clamp(value, -1.0f, 1.0f) : 0.0f;
            }
            maximum = std::max(maximum, sample_peak * (guard ? guard_gain : 1.0f));
        }
        peak.store(std::max(maximum, peak.load(std::memory_order_relaxed) * 0.91f), std::memory_order_relaxed);
        clipped.fetch_add(limited, std::memory_order_relaxed);
    }
    HRESULT run() {
        Com com;
        if (FAILED(com.result)) return com.result;
        ComPtr<IMMDeviceEnumerator> devices;
        ComPtr<IMMDevice> device;
        ComPtr<IAudioClient> client;
        HRESULT hr = enumerator(devices);
        if (FAILED(hr)) return hr;
        hr = endpoint[0] ? devices->GetDevice(endpoint, &device) :
                           devices->GetDefaultAudioEndpoint(direction ? eCapture : eRender, eMultimedia, &device);
        if (FAILED(hr)) return hr;
        hr = device->Activate(__uuidof(IAudioClient), CLSCTX_INPROC_SERVER, nullptr, &client);
        if (FAILED(hr)) return hr;
        constexpr unsigned frame_size = channels * sizeof(float);
        WAVEFORMATEX format{WAVE_FORMAT_IEEE_FLOAT, channels, rate, rate * frame_size, frame_size, 32, 0};
        constexpr DWORD flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
                              | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY | AUDCLNT_STREAMFLAGS_NOPERSIST;
        hr = client->Initialize(AUDCLNT_SHAREMODE_SHARED, flags, 0, 0, &format, nullptr);
        if (FAILED(hr)) return hr;
        Handle event{CreateEventW(nullptr, FALSE, FALSE, nullptr)};
        if (!event.value) return HRESULT_FROM_WIN32(GetLastError());
        hr = client->SetEventHandle(event.value);
        if (FAILED(hr)) return hr;
        REFERENCE_TIME latency = 0;
        client->GetStreamLatency(&latency);
        latency_ms = static_cast<float>(latency / 10'000.0);
        ComPtr<IAudioRenderClient> renderer;
        ComPtr<IAudioCaptureClient> recorder;
        UINT32 capacity = 0;
        hr = client->GetBufferSize(&capacity);
        if (FAILED(hr)) return hr;
        if (direction) hr = client->GetService(IID_PPV_ARGS(&recorder));
        else hr = client->GetService(IID_PPV_ARGS(&renderer));
        if (FAILED(hr)) return hr;
        status = S_OK;
        SetEvent(ready.value);
        HANDLE startup[] = {stop.value, launch.value};
        if (WaitForMultipleObjects(2, startup, FALSE, INFINITE) != WAIT_OBJECT_0 + 1) return S_OK;
        if (renderer) {
            BYTE* initial = nullptr;
            hr = renderer->GetBuffer(capacity, &initial);
            if (FAILED(hr)) return hr;
            hr = renderer->ReleaseBuffer(capacity, AUDCLNT_BUFFERFLAGS_SILENT);
            if (FAILED(hr)) return hr;
        }
        hr = client->Start();
        if (FAILED(hr)) return hr;
        started.store(true);
        DWORD task = 0;
        HANDLE priority = AvSetMmThreadCharacteristicsW(L"Pro Audio", &task);
        _mm_setcsr(_mm_getcsr() | 0x8040); // Flush denormals on this audio thread.
        LARGE_INTEGER clock_rate{};
        QueryPerformanceFrequency(&clock_rate);
        HANDLE events[] = {stop.value, event.value};
        unsigned empty = 0;
        for (;;) {
            DWORD signal = stop_ramp ? WaitForSingleObject(event.value, 200) :
                                       WaitForMultipleObjects(2, events, FALSE, 2000);
            if (stop_ramp && signal == WAIT_OBJECT_0) signal = WAIT_OBJECT_0 + 1;
            if (signal == WAIT_OBJECT_0 && direction) break;
            if (signal == WAIT_OBJECT_0) {
                stop_ramp = 1;
                continue;
            } else if (signal != WAIT_OBJECT_0 + 1) {
                if (signal == WAIT_TIMEOUT && !stop_ramp) hr = AUDCLNT_E_DEVICE_INVALIDATED;
                break;
            }
            LARGE_INTEGER begin{}, end{};
            QueryPerformanceCounter(&begin);
            if (renderer) {
                UINT32 padding = 0;
                hr = client->GetCurrentPadding(&padding);
                if (FAILED(hr)) break;
                UINT32 requested = capacity - padding;
                if (!requested) continue;
                BYTE* bytes = nullptr;
                hr = renderer->GetBuffer(requested, &bytes);
                if (FAILED(hr)) break;
                float* data = reinterpret_cast<float*>(bytes);
                unsigned delivered = ring.pop(data, requested);
                if (delivered < requested) {
                    memset(data + delivered * channels, 0, (requested - delivered) * channels * sizeof(float));
                    if (!finished.load(std::memory_order_acquire) && !stop_ramp) ++underruns;
                }
                process(data, requested);
                hr = renderer->ReleaseBuffer(requested, 0);
                if (FAILED(hr)) break;
                frames.fetch_add(delivered, std::memory_order_relaxed);
                if (stop_ramp >= rate / 50) break;
                if (!delivered && finished.load(std::memory_order_acquire)) {
                    if (++empty >= 4) { drained = true; break; }
                } else empty = 0;
            } else {
                // A packet train cannot monopolize this worker indefinitely.
                for (unsigned packets = 0; packets < 8; ++packets) {
                    UINT32 count = 0;
                    hr = recorder->GetNextPacketSize(&count);
                    if (FAILED(hr) || !count) break;
                    BYTE* data = nullptr;
                    DWORD flags_read = 0;
                    hr = recorder->GetBuffer(&data, &count, &flags_read, nullptr, nullptr);
                    if (FAILED(hr)) break;
                    auto* audio = reinterpret_cast<float*>(data);
                    bool silent = (flags_read & AUDCLNT_BUFFERFLAGS_SILENT) != 0;
                    unsigned written = ring.push(silent ? nullptr : audio, count);
                    if (written < count || ((flags_read & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY) && frames)) ++underruns;
                    frames.fetch_add(written, std::memory_order_relaxed);
                    hr = recorder->ReleaseBuffer(count);
                    if (FAILED(hr)) break;
                }
                if (FAILED(hr)) break;
            }
            QueryPerformanceCounter(&end);
            unsigned elapsed = static_cast<unsigned>((end.QuadPart - begin.QuadPart) * 1'000'000 / clock_rate.QuadPart);
            unsigned bucket = static_cast<unsigned>(std::lower_bound(std::begin(limits), std::end(limits), elapsed) - limits);
            histogram[bucket].fetch_add(1, std::memory_order_relaxed);
            ++callbacks;
            last_us.store(elapsed, std::memory_order_relaxed);
            max_us.store(std::max(max_us.load(std::memory_order_relaxed), elapsed), std::memory_order_relaxed);
            total_us.fetch_add(elapsed, std::memory_order_relaxed);
        }
        if (priority) AvRevertMmThreadCharacteristics(priority);
        client->Stop();
        return hr;
    }
};
}

API Watch* audio_watch() {
    auto watch = std::unique_ptr<Watch>(new (std::nothrow) Watch);
    if (!watch || FAILED(enumerator(watch->devices))) return nullptr;
    watch->notifications.Attach(new (std::nothrow) Notifications);
    if (!watch->notifications || FAILED(watch->devices->RegisterEndpointNotificationCallback(watch->notifications.Get())))
        return nullptr;
    watch->registered = true;
    return watch.release();
}
API unsigned audio_generation(Watch* watch) { return watch->notifications->events.load(); }
API void audio_unwatch(Watch* watch) { delete watch; }

API int audio_endpoints(Endpoint* out, unsigned limit) {
    Com com;
    ComPtr<IMMDeviceEnumerator> devices;
    if (FAILED(enumerator(devices))) return -1;
    unsigned cursor = 0;
    for (EDataFlow flow : {eRender, eCapture}) {
        wchar_t* defaults[ERole_enum_count]{};
        for (int i = 0; i < ERole_enum_count; ++i) {
            ComPtr<IMMDevice> device;
            if (SUCCEEDED(devices->GetDefaultAudioEndpoint(flow, static_cast<ERole>(i), &device))) device->GetId(&defaults[i]);
        }
        ComPtr<IMMDeviceCollection> collection;
        UINT count = 0;
        if (SUCCEEDED(devices->EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, &collection))) collection->GetCount(&count);
        for (UINT i = 0; i < count && cursor < limit; ++i) {
            ComPtr<IMMDevice> device;
            wchar_t* id = nullptr;
            if (FAILED(collection->Item(i, &device)) || FAILED(device->GetId(&id))) continue;
            Endpoint& record = out[cursor++];
            record = {};
            wcsncpy_s(record.id, id, _TRUNCATE);
            for (int k = 0; k < ERole_enum_count; ++k)
                if (defaults[k] && wcscmp(id, defaults[k]) == 0) record.roles |= 1u << k;
            CoTaskMemFree(id);
            record.capture = flow == eCapture;
            ComPtr<IPropertyStore> props;
            if (SUCCEEDED(device->OpenPropertyStore(STGM_READ, &props))) {
                property(props.Get(), PKEY_Device_FriendlyName, record.label);
                property(props.Get(), PKEY_Device_InstanceId, record.instance);
                PROPVARIANT value{};
                constexpr PROPERTYKEY container_key{{0x8c7ed206, 0x3f8a, 0x4827,
                    {0xb3, 0xab, 0xae, 0x9e, 0x1f, 0xae, 0xfc, 0x6c}}, 2};
                if (SUCCEEDED(props->GetValue(container_key, &value))) {
                    if (value.vt == VT_CLSID && value.puuid) StringFromGUID2(*value.puuid, record.container, 40);
                    if (value.vt == VT_LPWSTR && value.pwszVal) wcsncpy_s(record.container, value.pwszVal, _TRUNCATE);
                }
                PropVariantClear(&value);
            }
            wcsncpy_s(record.transport, bus_type(record.instance, record.id), _TRUNCATE);
            ComPtr<IAudioClient> client;
            WAVEFORMATEX* format = nullptr;
            if (SUCCEEDED(device->Activate(__uuidof(IAudioClient), CLSCTX_INPROC_SERVER, nullptr, &client))
                && SUCCEEDED(client->GetMixFormat(&format))) {
                record.rate = format->nSamplesPerSec;
                record.channels = format->nChannels;
                CoTaskMemFree(format);
            }
        }
        for (auto* id : defaults) CoTaskMemFree(id);
    }
    return static_cast<int>(cursor);
}

API Stream* audio_open(const wchar_t* id, unsigned rate, unsigned capture, const Config* config, int32_t* error) {
    *error = E_INVALIDARG;
    if (rate < 8000 || rate > 384000 || capture > 1 || !config || !valid(*config)) return nullptr;
    auto stream = std::unique_ptr<Stream>(new (std::nothrow) Stream(id, rate, capture, *config));
    *error = E_OUTOFMEMORY;
    if (!stream || !stream->ready.value || !stream->stop.value || !stream->launch.value) return nullptr;
    auto* raw = stream.get();
    try {
        stream->worker = std::thread([raw] {
            raw->status = raw->run();
            SetEvent(raw->ready.value);
        });
    } catch (...) { return nullptr; }
    WaitForSingleObject(stream->ready.value, INFINITE);
    *error = stream->status.load();
    return SUCCEEDED(*error) ? stream.release() : nullptr;
}
API void audio_start(Stream* stream) { SetEvent(stream->launch.value); }
API void audio_close(Stream* stream) { delete stream; }
API void audio_finish(Stream* stream) { stream->finished.store(true, std::memory_order_release); }
API unsigned audio_write(Stream* stream, const float* data, unsigned count) { return stream->ring.push(data, count); }
API unsigned audio_read(Stream* stream, float* data, unsigned count) { return stream->ring.pop(data, count); }
API int audio_update(Stream* stream, const Config* config) { return stream->update(*config); }
API void audio_metrics(Stream* stream, Metrics* out) {
    *out = {stream->peak, stream->latency_ms, stream->underruns, stream->clipped, stream->callbacks,
            stream->last_us, stream->max_us, stream->ring.size(), stream->started, stream->drained,
            stream->status, stream->total_us, stream->frames, {}};
    for (unsigned index = 0; index < 12; ++index) out->histogram[index] = stream->histogram[index];
}

API int audio_process(const Config* config, unsigned rate, float* data, unsigned count) {
    if (!config || !valid(*config) || rate < 8000 || rate > 384000) return -1;
    const auto stream = std::unique_ptr<Stream>(new (std::nothrow) Stream(nullptr, rate, 0, *config));
    if (!stream) return -2;
    stream->volume_ramp = rate / 50;
    stream->process(data, count);
    return 0;
}
