// SPDX-License-Identifier: GPL-3.0-or-later
#ifdef NDEBUG
#undef NDEBUG
#endif
#include "IdentityProbe.h"
#include <cassert>
#include <algorithm>
#include <iostream>

namespace p = asb::flydigi::apex6;
class Fake final : public asb::platform::HidTransport {
public:
    asb::HidDeviceInfo device;
    std::vector<std::vector<std::uint8_t>> replies;
    unsigned writes = 0, reads = 0;
    bool disconnected = false;
    Fake() {
        device.vendorId = p::kVendorId; device.productId = p::kProductId;
        device.usagePage = p::kUsagePage; device.usage = 1;
        device.inputReportLength = 32; device.outputReportLength = 33;
    }
    bool isOpen() const noexcept override { return true; }
    const asb::HidDeviceInfo& info() const noexcept override { return device; }
    bool writeOutputReport(std::span<const std::uint8_t> bytes, std::string&) override {
        ++writes;
        const auto expected = p::buildGetInfo();
        assert(std::equal(bytes.begin(), bytes.end(), expected.begin(), expected.end()));
        return true;
    }
    asb::platform::HidReadStatus readInputReport(std::span<std::uint8_t> out,
            std::chrono::milliseconds, std::size_t& count, std::string& error) override {
        ++reads;
        if (disconnected) { error = "Disconnected"; return asb::platform::HidReadStatus::Error; }
        if (!writes || replies.empty()) return asb::platform::HidReadStatus::Timeout;
        auto reply = replies.front(); replies.erase(replies.begin());
        count = reply.size(); std::copy(reply.begin(), reply.end(), out.begin());
        return asb::platform::HidReadStatus::Data;
    }
};
std::vector<std::uint8_t> response(std::uint8_t model, std::uint8_t features) {
    std::vector<std::uint8_t> r(32);
    r[0] = 0x5a; r[1] = 0xa5; r[2] = 1; r[3] = 1; r[4] = 0;
    r[5] = model; r[6] = 0; r[29] = features; r[31] = p::checksum(r);
    return r;
}
int main() {
    for (auto model : {0x95, 0x96, 0x98, 0x99}) {
        Fake f; f.replies.push_back(response(model, 0x90));
        const auto result = bringup::inspectIdentity(f);
        assert(result.identity && result.identity->deviceType == model && f.writes == 1 && result.querySent);
        // Unknown models are recorded for analysis, never promoted to known Pro.
        assert(p::isProDeviceType(model) == (model == 0x96 || model == 0x98));
    }
    for (int fault = 0; fault < 4; ++fault) {
        Fake f; auto r = response(0x96, 0x90);
        if (fault == 0) r[31] ^= 1;
        if (fault == 1) r.resize(31);
        if (fault == 2) r[3] = 2;
        if (fault == 3) r.push_back(0);
        f.replies.push_back(r);
        const auto result = bringup::inspectIdentity(f);
        assert(!result.identity && result.replies.size() == 1 && f.writes == 1);
    }
    { Fake f; f.device.usagePage = 0xffef; assert(!bringup::inspectIdentity(f).identity && !f.writes); }
    { Fake f; f.device.outputReportLength = 65; assert(!bringup::inspectIdentity(f).identity && !f.writes); }
    { Fake f; assert(!bringup::inspectIdentity(f).identity && f.writes == 1); }
    { Fake f; f.disconnected = true; assert(!bringup::inspectIdentity(f).identity && !f.writes); }
    { Fake f; f.replies.assign(200, std::vector<std::uint8_t>(32));
      const auto result = bringup::inspectIdentity(f);
      assert(!result.identity && result.replies.size() == 128 && f.reads == 129 && f.writes == 1); }
    { Fake f; f.replies.push_back(response(0x96, 0));
      const auto result = bringup::inspectIdentity(f);
      assert(result.identity && !result.identity->hasGripHaptics() && !result.identity->hasTriggerHaptics()); }
    std::cout << "SIMULATED: identity-only exchange and failure paths passed; no hardware tested\n";
}
