// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <cmath>
#include <cstdint>

namespace xhaptics_feedback {
// 48 kHz, two second-order low passes at 190 Hz plus a DC blocker at 25 Hz.
// State belongs to the decoder thread. Output is a 1 kHz actuator signal.
struct LowPass {
    double x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    double step(double x) {
        static const double k = std::tan(3.141592653589793 * 190. / 48000.);
        static const double norm = 1. / (1. + std::sqrt(2.) * k + k*k);
        static const double b = k*k*norm;
        static const double a1 = 2.*(k*k-1.)*norm;
        static const double a2 = (1.-std::sqrt(2.)*k+k*k)*norm;
        const double y = b*(x + 2.*x1 + x2) - a1*y1 - a2*y2;
        x2=x1; x1=x; y2=y1; y1=y;
        return y;
    }
};

struct AudioBand {
    LowPass first, second;
    double dc = 0;
    double step(double value) {
        dc += .003267 * (value - dc);
        return second.step(first.step(value - dc));
    }
};

struct AudioHaptics {
    AudioBand band[2];
    unsigned phase = 0;
    static double sample(float x) {
        if (!std::isfinite(x)) return 0;
        return x < -1 ? -1 : x > 1 ? 1 : x;
    }
    static double sample(int16_t x) { return x / 32768.; }

    template<typename T>
    static double downmix(const T* data, int channels, int side) {
        double x = sample(data[side]);
        if (channels > 2) {
            // SDL channel layout: front, centre/LFE, paired surrounds.
            x += .25*sample(data[2]) + .75*sample(data[3]) + .4*sample(data[4+side]);
            if (channels == 8) x += .4*sample(data[6+side]);
            x *= .6;
        }
        return x;
    }

    template<typename T, typename Emit>
    void process(const T* data, int frames, int channels, Emit emit) {
        if (!data || (channels != 2 && channels != 6 && channels != 8)) return;
        for (int i=0; i<frames; ++i, data+=channels) {
            double values[2];
            for (int side=0; side<2; ++side) {
                const double x = downmix(data, channels, side);
                values[side] = band[side].step(x);
            }
            if (++phase == 48) {
                phase = 0;
                emit(values[0], values[1]);
            }
        }
    }
};
}
