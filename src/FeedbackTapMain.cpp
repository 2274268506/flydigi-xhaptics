// SPDX-License-Identifier: GPL-3.0-or-later
// Reuses the preserved ApexSenseBridge UHID/USB report implementation.
// This receiver never opens the physical Flydigi device or sends motor packets.
#include "platform/linux/UhidDevice.h"
#include "cli/JsonSupport.h"
#include <array>
#include <chrono>
#include <cerrno>
#include <cstring>
#include <csignal>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <stdexcept>
#include <vector>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <unistd.h>

namespace backend = asb::platform::linux_backend;
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;
namespace {
volatile std::sig_atomic_t stopping = 0;
void stop(int) { stopping = 1; }
constexpr char kUnique[] = "f2:99:00:00:00:01";
constexpr std::array<std::uint8_t, 6> kAddress{1, 0, 0, 0, 0x99, 0xf2};
std::string textFile(const fs::path& path) {
    std::ifstream input(path);
    std::string line;
    std::getline(input, line);
    return line;
}
void jsonString(const std::string& value) { std::cout << '"' << asb::cli::jsonEscape(value) << '"'; }
std::uint64_t monotonicNs() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count();
}
struct Capture {
    unsigned outputs = 0, rumbleUpdates = 0;
    bool expectedNonzero = false, zeroAfterExpected = false;
    void feedback(const asb::dualsense::DualSenseFeedback& f) {
        ++outputs;
        if (!f.requestsRumbleUpdate()) return;
        ++rumbleUpdates;
        if (f.rumbleLeft == 64 && f.rumbleRight == 32) expectedNonzero = true;
        if (expectedNonzero && f.rumbleLeft == 0 && f.rumbleRight == 0) zeroAfterExpected = true;
        std::cout << "{\"event\":\"virtual_rumble\",\"monotonic_ns\":" << monotonicNs()
                  << ",\"left\":" << unsigned(f.rumbleLeft) << ",\"right\":" << unsigned(f.rumbleRight)
                  << ",\"physical_motor_forwarded\":false}\n" << std::flush;
    }
};
// The endpoint must be this process's synthetic UHID identity, never a generic
// VID or first gamepad node. Recheck kernel identity after opening the fd.
int openVirtualFeedback(std::string& path, std::string& error) {
    std::error_code ec;
    for (const auto& entry : fs::directory_iterator("/sys/class/input", ec)) {
        if (!entry.path().filename().string().starts_with("event")) continue;
        const auto dev = entry.path() / "device";
        const auto canonical = fs::canonical(dev, ec);
        if (ec || !canonical.string().starts_with("/sys/devices/virtual/misc/uhid/") ||
            textFile(dev / "uniq") != kUnique) continue;
        const auto ff = textFile(dev / "capabilities/ff");
        if (ff.empty() || ff.find_first_not_of("0 \t") == std::string::npos) continue;
        path = "/dev/input/" + entry.path().filename().string();
        const int fd = ::open(path.c_str(), O_RDWR | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) {
            // sysfs can precede devtmpfs creation or desktop ACL assignment.
            // Wait within the bounded test lifetime; never alter permissions.
            if (errno != ENOENT && errno != EACCES && errno != EAGAIN)
                error = "Cannot open this virtual FF node: " + std::string(std::strerror(errno));
            return -1;
        }
        input_id id{};
        std::array<char, 128> unique{};
        if (::ioctl(fd, EVIOCGID, &id) < 0 || id.vendor != 0x054c || id.product != 0x0ce6 ||
            ::ioctl(fd, EVIOCGUNIQ(unique.size()), unique.data()) < 0 || std::string(unique.data()) != kUnique) {
            ::close(fd); error = "Virtual FF identity changed before open"; return -1;
        }
        return fd;
    }
    if (ec) error = "Cannot enumerate virtual input nodes: " + ec.message();
    return -1;
}
bool play(int fd, int id, bool enabled, std::string& error) {
    input_event event{};
    event.type = EV_FF; event.code = static_cast<__u16>(id); event.value = enabled ? 1 : 0;
    if (::write(fd, &event, sizeof(event)) != sizeof(event)) { error = "Virtual FF play/stop write failed"; return false; }
    return true;
}
int offlineTest() {
    std::array<std::uint8_t, 48> report{};
    report[0] = 2; report[1] = 1; report[3] = 32; report[4] = 64;
    const auto active = backend::decodeUsbOutput(report);
    Capture capture;
    if (!active || !active->requestsRumbleUpdate()) return 1;
    capture.feedback(*active);
    report[3] = report[4] = 0;
    const auto neutral = backend::decodeUsbOutput(report);
    if (!neutral || !neutral->requestsRumbleUpdate()) return 1;
    capture.feedback(*neutral);
    if (backend::decodeUsbOutput(std::span<const std::uint8_t>(report).first(47))) return 1;
    report[0] = 1;
    if (backend::decodeUsbOutput(report)) return 1;
    std::cout << "{\"classification\":\"offline synthetic decode only\",\"kernel_device_created\":false,\"passed\":"
              << (capture.expectedNonzero && capture.zeroAfterExpected ? "true" : "false") << "}\n";
    return capture.expectedNonzero && capture.zeroAfterExpected ? 0 : 1;
}
}
int main(int argc, char** argv) {
    bool create = false, selftest = false;
    int seconds = 5;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--help") {
            std::cout << "rumble-tap --create [--selftest] [--seconds 1..30]\n"
                         "Creates a temporary virtual DualSense and records its rumble messages.\n"
                         "Selftest sends FF_RUMBLE only to that virtual device; no physical pad is opened.\n"
                         "--offline-selftest decodes synthetic bytes without creating any device.\n";
            return 0;
        }
        if (arg == "--offline-selftest" && argc == 2) return offlineTest();
        if (arg == "--create") create = true;
        else if (arg == "--selftest") selftest = true;
        else if (arg == "--seconds" && i + 1 < argc) {
            try {
                const std::string number = argv[++i];
                std::size_t end = 0;
                seconds = std::stoi(number, &end);
                if (end != number.size()) throw std::invalid_argument("duration");
            } catch (...) { std::cerr << "Invalid duration\n"; return 2; }
        } else { std::cerr << "Use --help\n"; return 2; }
    }
    if (!create || seconds < 1 || seconds > 30) { std::cerr << "Explicit --create and bounded duration required\n"; return 2; }
    std::signal(SIGINT, stop); std::signal(SIGTERM, stop);
    // Do not submit selftest feedback to a preexisting receiver with the same
    // synthetic identity. The kernel also rejects duplicate DualSense MACs.
    for (const auto& entry : fs::directory_iterator("/sys/class/input")) {
        if (entry.path().filename().string().starts_with("event") && textFile(entry.path() / "device/uniq") == kUnique) {
            std::cerr << "Synthetic identity already present; refusing ambiguous receiver\n";
            return 2;
        }
    }
    backend::UhidDevice pad;
    std::string error, endpoint;
    int ffFd = -1;
    ff_effect effect{}; effect.id = -1;
    bool uploaded = false, stopSent = false;
    Capture capture;
    Clock::time_point playedAt{};
    if (!pad.create(kAddress, error)) { std::cerr << error << '\n'; return 1; }
    std::cout << "{\"event\":\"virtual_created\",\"unique\":\"" << kUnique
              << "\",\"physical_device_opened\":false,\"input_forwarded\":false}\n" << std::flush;
    const auto deadline = Clock::now() + std::chrono::seconds(seconds);
    auto nextInput = Clock::now();
    while (!stopping && Clock::now() < deadline && error.empty()) {
        if (!pad.dispatch([&](const auto& f) { capture.feedback(f); }, error)) break;
        if (pad.started() && Clock::now() >= nextInput) {
            if (!pad.update({}, error)) break;
            nextInput = Clock::now() + 4ms;
        }
        if (selftest && pad.started() && ffFd < 0) {
            ffFd = openVirtualFeedback(endpoint, error);
            if (ffFd >= 0) {
                effect.type = FF_RUMBLE;
                effect.u.rumble.strong_magnitude = 0x4000;
                effect.u.rumble.weak_magnitude = 0x2000;
                effect.replay.length = 300;
                if (::ioctl(ffFd, EVIOCSFF, &effect) < 0) { error = "Virtual FF upload failed"; break; }
                uploaded = true;
                if (!play(ffFd, effect.id, true, error)) break;
                playedAt = Clock::now();
            }
        }
        if (uploaded && !stopSent && Clock::now() - playedAt > 150ms) {
            if (!play(ffFd, effect.id, false, error)) break;
            stopSent = true;
        }
        if (selftest && stopSent && capture.expectedNonzero && capture.zeroAfterExpected) break;
        pollfd event{pad.nativeHandle(), POLLIN, 0};
        if (::poll(&event, 1, 2) < 0 && !stopping) { error = "Virtual UHID poll failed"; break; }
    }
    if (ffFd >= 0) {
        if (uploaded) {
            std::string ignored;
            (void)play(ffFd, effect.id, false, ignored);
            (void)::ioctl(ffFd, EVIOCRMFF, effect.id);
        }
        ::close(ffFd);
    }
    pad.close();
    if (selftest && !uploaded && error.empty()) error = "Timed out waiting for this virtual FF endpoint and its desktop ACL";
    const bool passed = error.empty() && (!selftest || (uploaded && stopSent && capture.expectedNonzero && capture.zeroAfterExpected));
    std::cout << "{\"classification\":\"local kernel UHID feedback receiver; not Moonlight/game/physical motor validation\","
                 "\"physical_device_opened\":false,\"input_forwarded\":false,\"selftest\":" << (selftest ? "true" : "false")
              << ",\"ff_endpoint\":"; jsonString(endpoint);
    std::cout << ",\"outputs\":" << capture.outputs << ",\"rumble_updates\":" << capture.rumbleUpdates
              << ",\"expected_nonzero_received\":" << (capture.expectedNonzero ? "true" : "false")
              << ",\"zero_after_expected\":" << (capture.zeroAfterExpected ? "true" : "false")
              << ",\"virtual_close_completed\":true,\"passed\":" << (passed ? "true" : "false") << ",\"error\":";
    jsonString(error); std::cout << "}\n";
    return passed ? 0 : 1;
}
