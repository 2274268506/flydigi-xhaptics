// SPDX-License-Identifier: GPL-3.0-or-later
#include "IdentityProbe.h"
#include "cli/JsonSupport.h"
#include <filesystem>
#include <iostream>
#include <memory>
#include <sstream>
#include <iomanip>
#include <algorithm>

namespace {
std::string hex(std::span<const std::uint8_t> bytes) {
    std::ostringstream out;
    for (auto b : bytes) out << std::hex << std::setw(2) << std::setfill('0') << unsigned(b);
    return out.str();
}
void emitJsonString(const std::string& text) { std::cout << '"' << asb::cli::jsonEscape(text) << '"'; }
}
int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--help") {
        std::cout << "apex6-inspect [--device /dev/hidrawN]\n"
                     "Sends only one GetInfo (0x01); never enables motors or changes settings.\n"
                     "Close other controller services first. Outputs JSON including raw replies.\n";
        return 0;
    }
    std::string device;
    if (argc == 3 && std::string(argv[1]) == "--device") device = argv[2];
    else if (argc != 1) { std::cerr << "Use --help\n"; return 2; }
    std::string error;
    auto candidates = asb::platform::enumerateHidDevices(error);
    std::erase_if(candidates, [&](const auto& i) {
        return !asb::flydigi::apex6::isProduct(i.vendorId, i.productId) ||
               i.usagePage != 0xffa0 || i.usage != 1 ||
               (!device.empty() && std::filesystem::path(i.path) != device);
    });
    bringup::IdentityResult result;
    std::string path;
    if (!error.empty()) result.error = error;
    else if (candidates.size() != 1) result.error = "Expected exactly one matching FFA0 interface; select --device when multiple pads exist";
    else {
        path = std::filesystem::path(candidates.front().path).string();
        std::unique_ptr<asb::platform::HidTransport, decltype(&asb::platform::destroyHidTransport)>
            transport(asb::platform::createHidTransport(candidates.front(), error),
                      asb::platform::destroyHidTransport);
        if (!transport) result.error = error;
        else result = bringup::inspectIdentity(*transport);
    }
    std::cout << "{\"schema\":1,\"operation\":\"identity-query-only\",\"device\":";
    emitJsonString(path);
    std::cout << ",\"error\":"; emitJsonString(result.error);
    std::cout << ",\"raw_replies_hex\":[";
    for (std::size_t n = 0; n < result.replies.size(); ++n) {
        if (n) std::cout << ',';
        emitJsonString(hex(result.replies[n]));
    }
    std::cout << "],\"identity\":";
    if (result.identity) {
        const auto& i = *result.identity;
        std::cout << "{\"model_id\":" << unsigned(i.deviceType)
                  << ",\"connection_byte\":" << unsigned(i.connectionMode)
                  << ",\"feature_byte\":" << unsigned(i.features)
                  << ",\"reference_known_pro\":" << (asb::flydigi::apex6::isProDeviceType(i.deviceType) ? "true" : "false")
                  << ",\"grip_capability_bit\":" << (i.hasGripHaptics() ? "true" : "false")
                  << ",\"trigger_capability_bit\":" << (i.hasTriggerHaptics() ? "true" : "false") << '}';
    } else std::cout << "null";
    std::cout << ",\"firmware_decoding\":\"not-implemented\",\"identity_query_sent\":"
              << (result.querySent ? "true" : "false") << ",\"motor_commands_sent\":0}\n";
    return result.identity ? 0 : 1;
}
