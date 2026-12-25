// SPDX-License-Identifier: GPL-3.0-or-later
// Header-only Moonlight feedback exit. No SDL/input/HID calls.
#pragma once

#include <atomic>
#include <array>
#include <cmath>
#include <mutex>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include "AudioHaptics.h"
#else
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#endif

namespace xhaptics_feedback {
// Bounded PCM recording: 60 s of 240-frame packets at 48 kHz is 12000 packets.
constexpr long kMaxRecordSeconds = 60;
constexpr unsigned kMaxRecordPackets = 12000;
struct Config {
    bool enabled = false;
    bool observeOnly = false;
    bool pcmObserve = false;
    bool pcmDiagnostics = false;
    unsigned recordSeconds = 0;
    bool continuous = false;   // raw PCM forwarding without the bounded recording window
    int player = -1;
    int fd = -1;
#ifdef _WIN32
    bool audioDsp = false;
    HANDLE pipe = INVALID_HANDLE_VALUE;
#else
    sockaddr_un address{};
#endif

    Config() {
        const char* path = std::getenv("XHAPTICS_FEEDBACK_SOCKET");
        if (!path || !*path) return; // No opt-in: preserve upstream behavior.
        enabled = true;
        const char* observe = std::getenv("XHAPTICS_FEEDBACK_OBSERVE_ONLY");
        observeOnly = observe && std::strcmp(observe, "1") == 0;
        const char* pcm = std::getenv("XHAPTICS_FEEDBACK_PCM_OBSERVE");
        pcmObserve = observeOnly && pcm && std::strcmp(pcm, "1") == 0;
        const char* diagnostic = std::getenv("XHAPTICS_FEEDBACK_PCM_DIAGNOSTICS");
        pcmDiagnostics = pcmObserve && diagnostic && std::strcmp(diagnostic, "1") == 0;
        const char* record = std::getenv("XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS");
        const char* continuousEnv = std::getenv("XHAPTICS_FEEDBACK_PCM_CONTINUOUS");
        continuous = pcmObserve && continuousEnv && std::strcmp(continuousEnv, "1") == 0;
        if (pcmObserve && record && *record) {
            char* tail = nullptr;
            errno = 0;
            const long duration = std::strtol(record, &tail, 10);
            if (!errno && tail && !*tail && duration >= 1 && duration <= kMaxRecordSeconds)
                recordSeconds = static_cast<unsigned>(duration);
        }
        const char* selected = std::getenv("XHAPTICS_FEEDBACK_PLAYER");
        char* end = nullptr;
        errno = 0;
        long value = selected ? std::strtol(selected, &end, 10) : -1;
        if (!selected || !*selected || !end || *end || errno || value < 0 || value > 15) {
            std::fprintf(stderr, "XHaptics: invalid explicit player; physical rumble suppressed, export disabled\n");
            return; // Invalid player: suppress feedback on every player, fail closed.
        }
        player = static_cast<int>(value);
#ifdef _WIN32
        const char* dsp = std::getenv("XHAPTICS_AUDIO_DSP");
        audioDsp = observeOnly && !pcmObserve && dsp && std::strcmp(dsp, "1") == 0;
        // Local message pipe created before launch. Never open arbitrary paths.
        constexpr char prefix[] = R"(\\.\pipe\xhaptics-)";
        if (std::strncmp(path, prefix, sizeof(prefix)-1) ||
            std::strlen(path) != sizeof(prefix)-1+32 ||
            std::strspn(path+sizeof(prefix)-1, "0123456789abcdef") != 32) return;
        pipe = CreateFileA(path, GENERIC_WRITE | FILE_WRITE_ATTRIBUTES, 0, nullptr,
                           OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr);
        if (pipe == INVALID_HANDLE_VALUE) return;
        DWORD mode = PIPE_NOWAIT;
        ULONG server = 0;
        const char* expected = std::getenv("XHAPTICS_PIPE_SERVER");
        if (!expected || !GetNamedPipeServerProcessId(pipe, &server) ||
            server != std::strtoul(expected, nullptr, 10) ||
            !SetNamedPipeHandleState(pipe, &mode, nullptr, nullptr)) return;
        fd = 1; // readiness flag only
#else
        if (*path != '/' || std::strlen(path) >= sizeof(address.sun_path)) {
            std::fprintf(stderr, "XHaptics: invalid feedback socket; selected physical rumble suppressed\n");
            return;
        }
        address.sun_family = AF_UNIX;
        std::strcpy(address.sun_path, path);
        fd = ::socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (fd < 0) std::fprintf(stderr, "XHaptics: export unavailable; selected physical rumble suppressed\n");
#endif
    }
    ~Config() {
#ifdef _WIN32
        if (pipe != INVALID_HANDLE_VALUE) CloseHandle(pipe);
#else
        if (fd >= 0) ::close(fd);
#endif
    }
    Config(const Config&) = delete;
    Config& operator=(const Config&) = delete;
};

inline Config& configuration() {
    static Config config;
    return config;
}

inline bool suppresses(unsigned int controller) {
    const Config& config = configuration();
    return config.enabled && (config.observeOnly || config.player < 0 ||
           controller == static_cast<unsigned>(config.player));
}

inline bool privateReceiver(const Config& config) {
#ifdef _WIN32
    return config.fd >= 0;
#else
    const char* path = config.address.sun_path;
    struct stat info{};
    if (::lstat(path, &info) || !S_ISSOCK(info.st_mode) || info.st_uid != ::getuid() || (info.st_mode & 0077)) return false;
    char parent[sizeof(sockaddr_un::sun_path)];
    std::strcpy(parent, path);
    char* slash = std::strrchr(parent, '/');
    if (!slash || slash == parent) return false;
    *slash = '\0';
    if (::lstat(parent, &info) || !S_ISDIR(info.st_mode) || info.st_uid != ::getuid() || (info.st_mode & 0077)) return false;
    return true;
#endif
}

inline uint64_t timestampNs() {
#ifdef _WIN32
    LARGE_INTEGER ticks, frequency;
    if (!QueryPerformanceFrequency(&frequency) || !QueryPerformanceCounter(&ticks)) return 0;
    return ticks.QuadPart / frequency.QuadPart * 1000000000ULL +
           ticks.QuadPart % frequency.QuadPart * 1000000000ULL / frequency.QuadPart;
#else
    timespec now{};
    if (::clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
    return static_cast<uint64_t>(now.tv_sec)*1000000000ULL + now.tv_nsec;
#endif
}

inline unsigned processId() {
#ifdef _WIN32
    return GetCurrentProcessId();
#else
    return static_cast<unsigned>(::getpid());
#endif
}

inline void sendFeedback(const Config& config, const void* data, unsigned size) {
#ifdef _WIN32
    DWORD written = 0;
    // PIPE_NOWAIT message writes are all-or-nothing. Drop on a full pipe.
    WriteFile(config.pipe, data, size, &written, nullptr);
#else
    ::sendto(config.fd, data, size, MSG_DONTWAIT | MSG_NOSIGNAL,
             reinterpret_cast<const sockaddr*>(&config.address), sizeof(config.address));
#endif
}

#ifdef _WIN32
// Process-scoped pipe, stream-scoped output. Order boundaries with feedback
// on the same message pipe, even when two sessions are started back to back.
inline void sendPadState(int32_t instance) {
    const Config& cfg = configuration();
    if (!cfg.observeOnly || cfg.fd < 0) return;
    uint8_t packet[24] = {'X','H','P','D',1,static_cast<uint8_t>(cfg.player),0,0};
    const uint32_t pid = processId();
    const uint64_t stamp = timestampNs();
    std::memcpy(packet + 8, &instance, 4);
    std::memcpy(packet + 12, &pid, 4);
    std::memcpy(packet + 16, &stamp, 8);
    sendFeedback(cfg, packet, sizeof(packet));
}

inline void streamBoundary(bool started) {
    const Config& cfg = configuration();
    if (!cfg.observeOnly || cfg.fd < 0) return;
    static std::atomic<uint32_t> serial{0};
    uint8_t packet[16] = {'X','H','S','T',1,static_cast<uint8_t>(cfg.player),
                          static_cast<uint8_t>(started),0};
    const uint32_t pid = processId(), seq = ++serial;
    std::memcpy(packet + 8, &pid, 4);
    std::memcpy(packet + 12, &seq, 4);
    sendFeedback(cfg, packet, sizeof(packet));
}
#endif

inline bool intercept(unsigned int controller, unsigned int low, unsigned int high, const char* kind,
                      const char* metadata = "", unsigned duration = 30000) {
    Config& config = configuration();
    static std::atomic<unsigned long long> sequence{0};
    if (!suppresses(controller)) return false;
    // Observation-only suppresses all players but exports only the explicitly
    // selected one. It is not a cross-application or kernel exclusivity claim.
    if (config.player >= 0 && controller != static_cast<unsigned>(config.player)) return true;
    // Suppression is independent of observer health. Never fall back to a
    // physical SDL write when the socket is missing/full or configuration bad.
    if (config.fd < 0 || !privateReceiver(config)) return true;
    const auto ns = static_cast<unsigned long long>(timestampNs());
    if (!ns) return true;
    char message[1024];
    int bytes = std::snprintf(message, sizeof(message),
        "{\"schema\":1,\"event\":\"moonlight_feedback\",\"kind\":\"%s\",\"player\":%u,"
        "\"low\":%u,\"high\":%u,\"duration_ms\":%u,\"monotonic_ns\":%llu,\"sequence\":%llu,"
        "\"pid\":%ld,\"physical_forwarded\":false%s}\n",
        kind, controller, low, high, duration, ns, ++sequence, static_cast<long>(processId()), metadata);
    if (bytes > 0 && bytes < static_cast<int>(sizeof(message))) {
        sendFeedback(config, message, bytes);
    }
    return true;
}

inline void hex_bytes(const uint8_t* data, unsigned count, char* out) {
    static const char digits[] = "0123456789abcdef";
    for (unsigned i = 0; i < count; ++i) {
        out[i * 2] = digits[data[i] >> 4];
        out[i * 2 + 1] = digits[data[i] & 0x0F];
    }
    out[count * 2] = '\0';
}

// Export a DualSense adaptive-trigger effect as bounded metadata (types + 10-byte
// payloads), then suppress physical forwarding. No audio/PCM. Sent only when the
// effect changes, so a vibrating trigger cannot flood the observer.
inline bool interceptAdaptive(unsigned player, unsigned validFlags, unsigned leftType,
                              const uint8_t* left, unsigned rightType, const uint8_t* right) {
    if (!suppresses(player)) return false;
    static std::array<std::atomic<uint32_t>, 16> lastSignature{};
    uint32_t signature = 2166136261u;
    const auto mix = [&](uint8_t byte) { signature = (signature ^ byte) * 16777619u; };
    mix(validFlags & 0xFF); mix(leftType & 0xFF); mix(rightType & 0xFF);
    for (unsigned i = 0; i < 10; ++i) { mix(left[i]); mix(right[i]); }
    if (player < 16 && lastSignature[player].exchange(signature) == signature) return true; // unchanged
    char leftHex[21], rightHex[21];
    hex_bytes(left, 10, leftHex);
    hex_bytes(right, 10, rightHex);
    char metadata[200];
    std::snprintf(metadata, sizeof(metadata),
        ",\"valid_flags\":%u,\"left_type\":%u,\"right_type\":%u,\"left_hex\":\"%s\",\"right_hex\":\"%s\"",
        validFlags, leftType, rightType, leftHex, rightHex);
    intercept(player, 0, 0, "adaptive", metadata, 0);
    return true;
}

// Reserved owner identity for a diagnostic backfill before the real
// SDL_JoystickID arrives; distinct from any SDL_JoystickID+1 (1..2^32).
constexpr uint64_t OBSERVER_OWNER = 0xFFFFFFFFFFFFFFFFULL;

struct PcmSlot {
    unsigned owners = 0;
    bool realRegistered = false;
    // Store SDL_JoystickID + 1 so zero remains the empty marker. A repeated
    // announcement for one joystick must not create a second slot owner.
    std::array<uint64_t, 16> instances{};
    uint64_t generation = 0;
    bool ambiguous = false;
    bool hasSequence = false;
    uint32_t lastSequence = 0;
    uint64_t recordStarted = 0;
    unsigned recordedFrames = 0;
    unsigned recordedPackets = 0;
};
struct PcmRegistry {
    std::mutex mutex;
    std::array<PcmSlot, 16> slots{};
};
inline PcmRegistry& pcmRegistry() { static PcmRegistry registry; return registry; }
inline void logPcmOptInState(unsigned slot) {
    const Config& config = configuration();
    if (!config.pcmDiagnostics) return;
    std::fprintf(stderr, "XHaptics PCM optin: slot=%u enabled=%d observeOnly=%d pcmObserve=%d config_player=%d fd=%d\n",
                 slot, config.enabled, config.observeOnly, config.pcmObserve, config.player, config.fd);
}
inline bool pcmOptIn(unsigned slot) {
    const Config& config = configuration();
    return config.enabled && config.observeOnly && config.pcmObserve && config.player >= 0 &&
           slot < 16 && slot == static_cast<unsigned>(config.player) && config.fd >= 0;
}
#ifdef _WIN32
inline bool pressureOptIn(unsigned player) {
    const auto& cfg = configuration();
    return pcmOptIn(player) || (cfg.audioDsp && cfg.fd >= 0 && player < 16 &&
                               player == static_cast<unsigned>(cfg.player));
}

// The decoder thread never opens a file, queues work or waits for the consumer.
inline void exportAudioHaptics(const void* buffer, int frames, int rate, int channels, bool floating) {
    const auto& cfg = configuration();
    if (!cfg.audioDsp || cfg.fd < 0 || rate != 48000 || frames <= 0 || frames > 5760) return;
    // HPSS needs the full spectrum. Keep each message under 4 KiB and
    // leave spectral processing to the local consumer, off the decode thread.
    static const bool spectral = [] {
        const char* flag = std::getenv("XHAPTICS_HPSS");
        return flag && std::strcmp(flag, "1") == 0;
    }();
    if (spectral) {
        if (!buffer || (channels != 2 && channels != 6 && channels != 8)) return;
        static std::atomic<uint32_t> audioSequence{0};
        const uint64_t stamp = timestampNs();
        const uint32_t pid = processId();
        for (int offset = 0; offset < frames; offset += 512) {
            uint8_t raw[24 + 512*4] = {'X','H','4','8',1,static_cast<uint8_t>(cfg.player)};
            const uint16_t n = frames-offset > 512 ? 512 : frames-offset;
            const uint32_t serial = ++audioSequence;
            std::memcpy(raw+6, &n, 2);
            std::memcpy(raw+8, &pid, 4);
            std::memcpy(raw+12, &serial, 4);
            std::memcpy(raw+16, &stamp, 8);
            for (int i=0; i<n; ++i) {
                const int pos = (offset+i)*channels;
                for (int side=0; side<2; ++side) {
                    const double v = floating ?
                        AudioHaptics::downmix(static_cast<const float*>(buffer)+pos, channels, side) :
                        AudioHaptics::downmix(static_cast<const int16_t*>(buffer)+pos, channels, side);
                    const int16_t q = v >= 1. ? 32767 : v <= -1. ? -32768 :
                        static_cast<int16_t>(v*32768.);
                    std::memcpy(raw+24+4*i+2*side, &q, 2);
                }
            }
            sendFeedback(cfg, raw, 24+4*n);
        }
        return;
    }
    static thread_local AudioHaptics filter;
    static thread_local uint64_t last = 0;
    static thread_local int layout = 0;
    static std::atomic<uint32_t> sequence{0};
    const auto now = timestampNs();
    if (now - last > 50000000ULL || layout != channels) filter = AudioHaptics{};
    last = now;
    layout = channels;
    uint8_t packet[24 + 120*4] = {'X','H','D','A',1,static_cast<uint8_t>(cfg.player)};
    uint16_t count = 0;
    auto append = [&](double left, double right) {
        auto quantize = [](double x) {
            return static_cast<int16_t>(std::lround((x < -1 ? -1 : x > 1 ? 1 : x) * 32767.));
        };
        const int16_t pair[] = {quantize(left), quantize(right)};
        std::memcpy(packet + 24 + count*4, pair, 4);
        ++count;
    };
    if (floating) filter.process(static_cast<const float*>(buffer), frames, channels, append);
    else filter.process(static_cast<const int16_t*>(buffer), frames, channels, append);
    if (!count) return;
    const uint32_t pid = processId(), seq = ++sequence;
    std::memcpy(packet+6, &count, 2);
    std::memcpy(packet+8, &pid, 4);
    std::memcpy(packet+12, &seq, 4);
    std::memcpy(packet+16, &now, 8);
    sendFeedback(cfg, packet, 24 + 4*count);
}

// Windows x64 little-endian. The pipe server independently verifies the client PID.
inline void sendPressure(uint8_t player, uint8_t left, uint8_t right) {
    if (!pressureOptIn(player)) return;
    const uint32_t pid = processId();
    const uint64_t stamp = timestampNs();
    uint8_t packet[20] = {'X', 'H', 'T', 'P', 1, player, left, right};
    std::memcpy(packet+8, &pid, 4);
    std::memcpy(packet+12, &stamp, 8);
    sendFeedback(configuration(), packet, sizeof(packet));
}
#endif
enum class PcmReason : unsigned {
    Registered, ReceiverUnavailable, Disabled, InvalidPayload, RegistryBusy,
    Unregistered, Ambiguous, Duplicate, OutOfOrder, Removed, Reset,
    AlreadyRegistered, UnknownRemoval, InvalidInstance, Count
};
inline void pcmDiagnostic(unsigned player, PcmReason reason, unsigned owners = 0,
                          uint64_t generation = 0, uint32_t received = 0,
                          uint32_t previous = 0) {
    if (!configuration().pcmDiagnostics) return;
    static std::array<std::atomic<unsigned>, static_cast<unsigned>(PcmReason::Count)> counters{};
    const unsigned index = static_cast<unsigned>(reason);
    const unsigned count = counters[index].fetch_add(1) + 1;
    // Four reports per reason per process. Counts are samples, not complete
    // per-callback totals; saturation cannot create unbounded diagnostic IO.
    if (count > 4) return;
    static const char* names[] = {"slot_registered", "receiver_unavailable", "disabled",
        "invalid_payload", "registry_busy", "unregistered_slot", "ambiguous_slot",
        "duplicate_sequence", "out_of_order_sequence", "slot_removed", "session_reset",
        "already_registered", "unknown_removal", "invalid_instance"};
    char metadata[320];
    std::snprintf(metadata, sizeof(metadata),
        ",\"reason\":\"%s\",\"reason_sample\":%u,\"sample_limit\":4,\"owners\":%u,"
        "\"slot_generation\":%llu,\"received_pcm_sequence\":%u,\"previous_pcm_sequence\":%u",
        names[index], count, owners, static_cast<unsigned long long>(generation), received, previous);
    // Also retain a bounded local log if the receiver is missing. No PCM data.
    std::fprintf(stderr, "XHaptics PCM diagnostic: %s player=%u owners=%u generation=%llu received=%u previous=%u sample=%u/4\n",
        names[index], player, owners, static_cast<unsigned long long>(generation), received, previous, count);
    intercept(player, 0, 0, "pcm_diagnostic", metadata, 0);
}
inline void resetPcmObservation() {
    auto& registry = pcmRegistry();
    std::lock_guard<std::mutex> lock(registry.mutex);
    for (auto& slot : registry.slots) {
        const uint64_t generation = slot.generation + 1;
        slot = PcmSlot{};
        slot.generation = generation;
    }
    if (configuration().player >= 0)
        pcmDiagnostic(static_cast<unsigned>(configuration().player), PcmReason::Reset);
}
inline bool registerPcmSlot(unsigned player, int32_t instance) {
    // This is explicitly a diagnostic receiver capability, not an emulated
    // DualSense identity or a working physical haptic renderer.
    if (!pcmOptIn(player)) {
        logPcmOptInState(player);
        pcmDiagnostic(player, PcmReason::Disabled);
        return false;
    }
    if (instance < 0) {
        pcmDiagnostic(player, PcmReason::InvalidInstance);
        return false;
    }
    if (!privateReceiver(configuration())) {
        pcmDiagnostic(player, PcmReason::ReceiverUnavailable);
        return false;
    }
    auto& registry = pcmRegistry();
    std::lock_guard<std::mutex> lock(registry.mutex);
    auto& slot = registry.slots[player];
    const uint64_t identity = static_cast<uint64_t>(static_cast<uint32_t>(instance)) + 1;
    if (slot.owners == 1 && slot.instances[0] == OBSERVER_OWNER) {
        // Replace the observer backfill placeholder with the real joystick id.
        slot.instances[0] = identity;
        slot.ambiguous = false;
        slot.realRegistered = true;
        pcmDiagnostic(player, PcmReason::Registered, 1, slot.generation);
        return true;
    }
    for (const auto owner : slot.instances) {
        if (owner == identity) {
            pcmDiagnostic(player, PcmReason::AlreadyRegistered, slot.owners, slot.generation);
            return slot.owners == 1 && !slot.ambiguous;
        }
    }
    if (slot.owners >= slot.instances.size()) {
        pcmDiagnostic(player, PcmReason::Ambiguous, slot.owners, slot.generation);
        return false;
    }
    if (!slot.owners) {
        ++slot.generation;
        slot.ambiguous = false;
        slot.hasSequence = false;
    }
    slot.instances[slot.owners++] = identity;
    slot.realRegistered = true;
    if (slot.owners > 1) slot.ambiguous = true;
    pcmDiagnostic(player, slot.ambiguous ? PcmReason::Ambiguous : PcmReason::Registered,
                  slot.owners, slot.generation);
    return !slot.ambiguous;
}
inline void unregisterPcmSlot(unsigned player, int32_t instance) {
    if (player >= 16 || instance < 0) return;
    auto& registry = pcmRegistry();
    std::lock_guard<std::mutex> lock(registry.mutex);
    auto& slot = registry.slots[player];
    const uint64_t identity = static_cast<uint64_t>(static_cast<uint32_t>(instance)) + 1;
    unsigned found = 0;
    while (found < slot.owners && slot.instances[found] != identity) ++found;
    if (found == slot.owners) {
        pcmDiagnostic(player, PcmReason::UnknownRemoval, slot.owners, slot.generation);
        return;
    }
    slot.instances[found] = slot.instances[slot.owners - 1];
    slot.instances[--slot.owners] = 0;
    if (!slot.owners) {
        ++slot.generation;
        slot.hasSequence = false;
    }
    pcmDiagnostic(player, PcmReason::Removed, slot.owners, slot.generation);
}
inline void exportRawPcm(unsigned player, uint32_t sequence, const uint8_t* pcm,
                         uint16_t frames, PcmSlot& slot) {
    const auto& config = configuration();
    if (!config.recordSeconds && !config.continuous) return;
    const auto ns = static_cast<unsigned long long>(timestampNs());
    if (!ns) return;
    if (!config.continuous) {
        if (!slot.recordStarted) slot.recordStarted = ns;
        if (ns - slot.recordStarted >= config.recordSeconds * 1000000000ULL ||
            slot.recordedFrames + frames > config.recordSeconds * 48000U || slot.recordedPackets >= kMaxRecordPackets) return;
        // A reconnect must not renew the process-wide raw export budget.
        static std::atomic<unsigned> totalFrames{0}, totalPackets{0};
        if (totalFrames.load() >= config.recordSeconds * 48000U || totalPackets.load() >= kMaxRecordPackets) return;
        const unsigned before = totalFrames.fetch_add(frames);
        const unsigned packets = totalPackets.fetch_add(1);
        if (before + frames > config.recordSeconds * 48000U || packets >= kMaxRecordPackets) return;
        slot.recordedFrames += frames;
        ++slot.recordedPackets;
    }
    if (!privateReceiver(config)) return;
    uint8_t packet[32 + 240 * 4]{};
    std::memcpy(packet, "XHPC", 4);
    packet[4] = 1;
    packet[5] = static_cast<uint8_t>(player);
    const auto writeLe = [&](unsigned offset, uint64_t value, unsigned size) {
        for (unsigned i = 0; i < size; ++i) packet[offset+i] = static_cast<uint8_t>(value >> (8*i));
    };
    writeLe(6,frames,2);writeLe(8,processId(),4);
    writeLe(12,sequence,4);writeLe(16,slot.generation,8);writeLe(24,ns,8);
    std::memcpy(packet+32,pcm,frames*4);
    sendFeedback(config, packet, 32+frames*4);
}
inline bool observePcm(unsigned player, uint32_t sequence, const uint8_t* pcm, uint16_t frames) {
    if (!pcmOptIn(player)) { logPcmOptInState(player); pcmDiagnostic(player, PcmReason::Disabled); return false; }
    if (!pcm || frames == 0 || frames > 240) {
        pcmDiagnostic(player, PcmReason::InvalidPayload, 0, 0, sequence);
        return false;
    }
    auto& registry = pcmRegistry();
    // Never wait behind a hotplug/session operation on the receive callback.
    std::unique_lock<std::mutex> lock(registry.mutex, std::try_to_lock);
    if (!lock.owns_lock()) { pcmDiagnostic(player, PcmReason::RegistryBusy, 0, 0, sequence); return false; }
    auto& slot = registry.slots[player];
    if (slot.owners == 0 && !slot.realRegistered) {
        // Self-heal: register an observer backfill so a late/absent SDL arrival
        // does not reject every PCM callback. The real joystick id replaces it
        // later if it arrives. After a real register+unregister we do NOT
        // backfill again, so a stale stream cannot be silently re-accepted.
        ++slot.generation;
        slot.ambiguous = false;
        slot.hasSequence = false;
        slot.instances[0] = OBSERVER_OWNER;
        slot.owners = 1;
        pcmDiagnostic(player, PcmReason::Registered, 1, slot.generation);
    } else if (slot.owners != 1 || slot.ambiguous) {
        pcmDiagnostic(player, slot.ambiguous || slot.owners > 1 ? PcmReason::Ambiguous : PcmReason::Unregistered,
                      slot.owners, slot.generation, sequence, slot.lastSequence);
        return false;
    }
    const uint32_t distance = sequence - slot.lastSequence;
    if (slot.hasSequence && (distance == 0 || distance >= 0x80000000U)) {
        pcmDiagnostic(player, distance == 0 ? PcmReason::Duplicate : PcmReason::OutOfOrder,
                      slot.owners, slot.generation, sequence, slot.lastSequence);
        return false;
    }
    slot.hasSequence = true;
    slot.lastSequence = sequence;
    exportRawPcm(player,sequence,pcm,frames,slot);
    unsigned peaks[2] = {0,0}, nonzero = 0;
    uint64_t sums[2] = {0,0};
    for (unsigned frame = 0; frame < frames; ++frame) {
        for (unsigned channel = 0; channel < 2; ++channel) {
            const unsigned offset = frame * 4 + channel * 2;
            const unsigned word = pcm[offset] | (static_cast<unsigned>(pcm[offset+1]) << 8);
            const int value = word >= 32768 ? static_cast<int>(word) - 65536 : static_cast<int>(word);
            const unsigned magnitude = value < 0 ? static_cast<unsigned>(-value) : static_cast<unsigned>(value);
            if (magnitude > peaks[channel]) peaks[channel] = magnitude;
            sums[channel] += static_cast<uint64_t>(magnitude) * magnitude;
            nonzero += magnitude != 0;
        }
    }
    char metadata[384];
    std::snprintf(metadata, sizeof(metadata),
        ",\"pcm_frames\":%u,\"pcm_sequence\":%u,\"slot_generation\":%llu,"
        "\"pcm_rate\":48000,\"pcm_channels\":2,\"pcm_format\":\"s16le\","
        "\"peak_left\":%u,\"peak_right\":%u,\"rms_left\":%u,\"rms_right\":%u,\"nonzero_samples\":%u",
        static_cast<unsigned>(frames), sequence, static_cast<unsigned long long>(slot.generation),
        peaks[0], peaks[1], static_cast<unsigned>(std::sqrt(static_cast<double>(sums[0])/frames)),
        static_cast<unsigned>(std::sqrt(static_cast<double>(sums[1])/frames)), nonzero);
    // No raw PCM, retained buffers, device/backend calls or deferred work.
    return intercept(player, 0, 0, "pcm_observed", metadata, 0);
}
} // namespace xhaptics_feedback
