// SPDX-License-Identifier: GPL-3.0-or-later
#include "IdentityProbe.h"
#include <algorithm>
#include <array>

namespace bringup {
IdentityResult inspectIdentity(asb::platform::HidTransport& transport) {
    namespace protocol = asb::flydigi::apex6;
    using asb::platform::HidReadStatus;
    using namespace std::chrono_literals;
    IdentityResult result;
    const auto& info = transport.info();
    if (!transport.isOpen() || !protocol::isProduct(info.vendorId, info.productId) ||
        info.usagePage != protocol::kUsagePage || info.usage != 1 ||
        info.inputReportLength != protocol::kFrameSize ||
        info.outputReportLength != protocol::kReportSize) {
        result.error = "Expected 37d7:2502 FFA0:0001 with 32-byte input and 33-byte hidraw output";
        return result;
    }
    std::array<std::uint8_t, 4096> buffer{};
    std::size_t size = 0;
    for (unsigned n = 0; n < 128; ++n) {
        const auto status = transport.readInputReport(buffer, 0ms, size, result.error);
        if (status == HidReadStatus::Error) return result;
        if (status == HidReadStatus::Timeout) break;
    }
    const auto request = protocol::buildGetInfo();
    if (!transport.writeOutputReport(request, result.error)) return result;
    result.querySent = true;
    const auto deadline = std::chrono::steady_clock::now() + 600ms;
    for (unsigned n = 0; n < 128; ++n) {
        const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::steady_clock::now());
        if (remaining <= 0ms) break;
        const auto status = transport.readInputReport(buffer, remaining, size, result.error);
        if (status == HidReadStatus::Error) return result;
        if (status == HidReadStatus::Timeout) break;
        if (size > buffer.size()) { result.error = "Invalid read size"; return result; }
        result.replies.emplace_back(buffer.begin(), buffer.begin() + size);
        // Dedicated interface reports exactly 32 bytes. Do not accept a prefix
        // of an oversized report or a different command as identity evidence.
        if (size != protocol::kFrameSize) continue;
        const auto report = std::span<const std::uint8_t>(buffer).first(size);
        // One-page response only: package count/index from the reference layout.
        if (report[3] != 1 || report[4] != 0) continue;
        result.identity = protocol::parseDeviceInfo(report);
        if (result.identity) return result;
    }
    result.error = "No valid single-page GetInfo response within bounded exchange";
    return result;
}
}
