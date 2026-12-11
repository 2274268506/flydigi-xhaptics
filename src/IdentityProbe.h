// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include "platform/HidTransport.h"
#include "flydigi/Apex6Protocol.h"
#include <optional>

namespace bringup {
struct IdentityResult {
    bool querySent = false;
    std::optional<asb::flydigi::apex6::DeviceInfo> identity;
    std::vector<std::vector<std::uint8_t>> replies;
    std::string error;
};
// Exactly one GetInfo request, bounded drain/read, no routing or motor writes.
IdentityResult inspectIdentity(asb::platform::HidTransport& transport);
}
