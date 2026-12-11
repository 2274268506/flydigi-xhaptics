// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <cstdint>

inline uint32_t selectToTouchpad(uint32_t buttons, uint32_t back, uint32_t touchpad, bool enabled)
{
    return enabled && (buttons & back) ? (buttons & ~back) | touchpad : buttons;
}
