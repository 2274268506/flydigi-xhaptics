// SPDX-License-Identifier: GPL-3.0-or-later
#include "MoonlightFeedbackExport.h"
int main() {
    using namespace xhaptics_feedback;
    if (std::getenv("XHAPTICS_PROBE_WAKE")) {
        streamBoundary(true);
        sendPadState(42);
        sendPressure(0, 73, 219);
        sendPadState(-1);
        sendPressure(0, 255, 255);
        sendPadState(43);
        sendPressure(0, 11, 22);
        Sleep(300);
        return 0;
    }
    if (std::getenv("XHAPTICS_PROBE_RECONNECT")) {
        for (int i = 0; i < 2; ++i) {
            resetPcmObservation();
            streamBoundary(true);
            if (!registerPcmSlot(0, 42)) return 6;
            sendPressure(0, 73, 219);
            uint8_t pcm[960]{};
            pcm[1] = 64;
            if (!observePcm(0, 1, pcm, 240)) return 7;
            intercept(0, 10000, 20000, "grip", "", 5000);
            streamBoundary(false);
            sendPressure(0, 255, 255);
            Sleep(20);
        }
        Sleep(200);
        return 0;
    }
    if (std::getenv("XHAPTICS_HPSS") && *std::getenv("XHAPTICS_HPSS") == '1') {
        uint32_t seed = 7;
        for (int n=0; n<24; ++n) {
            int16_t samples[480]{};
            for (int i=0; i<240; ++i) {
                seed = seed*1664525u+1013904223u;
                samples[i*2] = static_cast<int16_t>(seed >> 16);
            }
            exportAudioHaptics(samples, 240, 48000, 2, false);
            Sleep(5);
        }
        Sleep(300);
        return 0;
    }
    if (configuration().audioDsp) {
        if (pcmOptIn(0) || !pressureOptIn(0)) return 5;
        sendPressure(0, 73, 219);
        // Isolated actuator test fixture. No playback, device or recording.
        for (int n=0; n<8; ++n) {
            int16_t block[480]{};
            if (!n) block[0] = 32767;
            exportAudioHaptics(block, 240, 48000, 2, false);
            Sleep(5);
        }
        Sleep(100);
        return 0;
    }
    if (!registerPcmSlot(0, 42)) return 2;
    if (!intercept(0, 10000, 20000, "grip", "", 100)) return 3;
    sendPressure(0, 73, 219);
    uint8_t silence[960]{};
    for (unsigned i=0; i<12; ++i) {
        if (!observePcm(0, i+1, silence, 240)) return 4;
        Sleep(5);
    }
    Sleep(100);
    return 0;
}
