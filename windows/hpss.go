// SPDX-License-Identifier: GPL-3.0-or-later
// Private stdin/stdout renderer. No capture, files containing audio, or HID.
package main

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	x "github.com/mkaliaha/openflydigi/xhaptics"
	"io"
	"math"
	"os"
)

type channel struct {
	grip    *x.StereoGrip
	limiter x.DefaultGripLimiter
}

func (c *channel) run(seq uint64, input *[2]x.Hop) []x.GripMotorFrame {
	if seq == 0 {
		c.grip.Reset()
		c.limiter.Reset()
	}
	block := c.grip.ProcessMotor(seq, input)
	frames := block.Samples[:block.Count]
	c.limiter.Apply(frames)
	return frames
}

// Local defaults designed for full-band effects and shorter trigger pulses.
func defaults(trigger bool) x.GripProfile {
	bands := []x.MapperBand{
		{LowHz: 110, HighHz: 900, CarrierHz: 58, GainDb: 2, ThresholdDb: -34, AttackMs: 3, ReleaseMs: 36},
		{LowHz: 900, HighHz: 3800, CarrierHz: 92, GainDb: 5, ThresholdDb: -34, AttackMs: 2, ReleaseMs: 19},
		{LowHz: 3800, HighHz: 10500, CarrierHz: 153, GainDb: 6, ThresholdDb: -31, AttackMs: 1, ReleaseMs: 9},
	}
	if trigger {
		bands = []x.MapperBand{
			{LowHz: 420, HighHz: 2600, CarrierHz: 86, GainDb: 3, ThresholdDb: -30, AttackMs: 1, ReleaseMs: 16},
			{LowHz: 2600, HighHz: 5400, CarrierHz: 142, GainDb: 6, ThresholdDb: -29, AttackMs: 1, ReleaseMs: 8},
			{LowHz: 5400, HighHz: 9600, CarrierHz: 172, GainDb: 5, ThresholdDb: -30, AttackMs: 1, ReleaseMs: 6},
		}
	}
	return x.GripProfile{
		HPSS: x.HPSSConfig{
			AnalysisLowHz: 95, AnalysisHighHz: 11000, HarmonicWindowMs: 240, HarmonicPercentile: 32, HarmonicToleranceHz: 95,
			PercussiveSpanHz: 375, MaskPower: 2, MaskFloor: .25, PeakClipRatioDb: 12, PeakClipTransitionHz: 650, PeakClipHighHz: 5500,
			OccupancyBandCount: 10, OccupancyContrastDb: 6, OccupancyThreshold: .32, OccupancyNarrowGain: .4,
			FluxLowHz: 1200, FluxHighHz: 10800, FluxFloorDb: -34, AbsFloorDb: -72, OnsetThreshold: 2.2,
			EventOccupancyThreshold: .25, EnhanceMaxDb: 4, EnhanceDecayMs: 18, EnhanceLockoutMs: 34},
		Mapper: x.MapperConfig{Bands: bands, PhaseOffsetRDeg: 180},
		AutoGain: &x.AutoGainConfig{HistorySeconds: 2, PeakPercentile: 92, BandHighPercentile: 85, BandLowPercentile: 20,
			ConfidenceStartDb: 5, ConfidenceEndDb: 18, ConfidenceSlope: 1.3, ReleaseMaxDbPerSec: 3, ReleaseDeadbandDb: 2,
			AttackDeadbandDb: 2, AttackDiscountDb: 1, AttackHoldSeconds: .25, MinCurrentPeakDb: -32, MaxCurrentPeakDb: 3,
			SilenceFreezeBelowDb: -60, TargetLevelDb: -20, AutoGainBandLowHz: 120, AutoGainBandHighHz: 10000},
	}
}

func read(path string, dst any) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	data, err := io.ReadAll(io.LimitReader(f, 65537))
	if err != nil {
		return err
	}
	if len(data) > 65536 {
		return fmt.Errorf("profile too large")
	}
	return json.Unmarshal(data, dst)
}

func run() error {
	var channels [2]channel
	if len(os.Args) != 1 && len(os.Args) != 4 {
		return fmt.Errorf("expected grip, trigger and gain profiles")
	}
	for i := range channels {
		profile := defaults(i == 1)
		if len(os.Args) == 4 {
			profile = x.GripProfile{}
			if err := read(os.Args[i+1], &profile); err != nil {
				return err
			}
			profile.AutoGain = new(x.AutoGainConfig)
			if err := read(os.Args[3], profile.AutoGain); err != nil {
				return err
			}
		}
		if len(profile.Mapper.Bands) > 16 || profile.HPSS.HarmonicWindowMs > 2000 {
			return fmt.Errorf("profile exceeds live limits")
		}
		g, err := x.NewStereoGrip(profile)
		if err != nil {
			return err
		}
		channels[i].grip = g
	}
	if _, err := os.Stdout.Write([]byte("XH01")); err != nil {
		return err
	}
	var raw [1 + x.HopSize*4]byte
	var seq uint64
	for {
		_, err := io.ReadFull(os.Stdin, raw[:])
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
		if raw[0] != 0 {
			seq = 0
		}
		var input [2]x.Hop
		for i := range x.HopSize {
			for side := range 2 {
				input[side][i] = float64(int16(binary.LittleEndian.Uint16(raw[1+4*i+2*side:]))) / 32768
			}
		}
		var out [1 + 16*11]byte
		for side := range channels {
			frames := channels[side].run(seq, &input)
			out[0] = byte(len(frames))
			for i, pair := range frames {
				pos := 1 + i*16 + side*8
				binary.LittleEndian.PutUint32(out[pos:], math.Float32bits(pair.Left))
				binary.LittleEndian.PutUint32(out[pos+4:], math.Float32bits(pair.Right))
			}
		}
		if _, err := os.Stdout.Write(out[:1+16*int(out[0])]); err != nil {
			return err
		}
		seq++
	}
}
func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
