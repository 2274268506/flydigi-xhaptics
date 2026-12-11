#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only controller capability report; never outputs to motors.

Reports:
  * the vendor hidraw candidate(s) used by this project
  * evdev gamepad nodes and decoded absolute axes (no gyro appears here normally)
  * whether SDL exposes accelerometer/gyro sensors (what Moonlight can forward)

No configuration writes, no motor, no audio capture. SDL is queried via ctypes
so no C toolchain is needed; if SDL is unavailable the sensor part is skipped.
"""
import argparse
import ctypes
import ctypes.util
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controller_selection import candidates

ABS_NAMES = {0: 'ABS_X', 1: 'ABS_Y', 2: 'ABS_Z', 3: 'ABS_RX', 4: 'ABS_RY', 5: 'ABS_RZ',
             6: 'ABS_THROTTLE', 7: 'ABS_RUDDER', 8: 'ABS_WHEEL', 9: 'ABS_GAS', 10: 'ABS_BRAKE',
             16: 'ABS_HAT0X', 17: 'ABS_HAT0Y', 18: 'ABS_HAT1X', 19: 'ABS_HAT1Y'}
KEY_GAMEPAD = 0x130  # BTN_SOUTH/BTN_GAMEPAD


def _bits(hextext):
    words = [int(w, 16) for w in hextext.split()] if hextext.strip() else []
    value = 0
    for index, word in enumerate(words):
        value |= word << (64 * index)
    return value


def decode_axes(abs_value):
    return [ABS_NAMES.get(code, f'ABS_{code}') for code in range(64) if abs_value & (1 << code)]


def summarize_input(vendor='37d7'):
    devices = []
    for event in sorted(Path('/sys/class/input').glob('event*')):
        device = event / 'device'
        try:
            if (device / 'id/vendor').read_text().strip() != vendor:
                continue
            name = (device / 'name').read_text().strip()
            key = _bits((device / 'capabilities/key').read_text())
            abs_value = _bits((device / 'capabilities/abs').read_text())
        except OSError:
            continue
        axes = decode_axes(abs_value)
        devices.append({'event': event.name, 'name': name,
                        'gamepad_button': bool(key & (1 << KEY_GAMEPAD)),
                        'axes': axes,
                        'has_gyro_axis': False})
    return devices


def sdl_sensors():
    libname = ctypes.util.find_library('SDL2') or 'libSDL2-2.0.so.0'
    try:
        sdl = ctypes.CDLL(libname)
    except OSError as exc:
        return {'available': False, 'error': str(exc)}
    sdl.SDL_Init.argtypes = [ctypes.c_uint32]
    sdl.SDL_Init.restype = ctypes.c_int
    sdl.SDL_NumJoysticks.restype = ctypes.c_int
    sdl.SDL_IsGameController.argtypes = [ctypes.c_int]
    sdl.SDL_IsGameController.restype = ctypes.c_int
    sdl.SDL_GameControllerOpen.argtypes = [ctypes.c_int]
    sdl.SDL_GameControllerOpen.restype = ctypes.c_void_p
    sdl.SDL_GameControllerName.argtypes = [ctypes.c_void_p]
    sdl.SDL_GameControllerName.restype = ctypes.c_char_p
    sdl.SDL_GameControllerHasSensor.argtypes = [ctypes.c_void_p, ctypes.c_int]
    sdl.SDL_GameControllerHasSensor.restype = ctypes.c_int
    sdl.SDL_GameControllerClose.argtypes = [ctypes.c_void_p]
    sdl.SDL_Quit.restype = None
    # SDL_SENSOR_ACCEL=1, SDL_SENSOR_GYRO=2
    SDL_INIT_GAMECONTROLLER = 0x00002000
    SDL_INIT_SENSOR = 0x00008000
    try:
        if sdl.SDL_Init(SDL_INIT_GAMECONTROLLER | SDL_INIT_SENSOR) != 0:
            return {'available': False, 'error': 'SDL_Init failed'}
        controllers = []
        for index in range(sdl.SDL_NumJoysticks()):
            if not sdl.SDL_IsGameController(index):
                continue
            handle = sdl.SDL_GameControllerOpen(index)
            if not handle:
                continue
            try:
                name = sdl.SDL_GameControllerName(handle)
                controllers.append({'index': index,
                                    'name': name.decode(errors='replace') if name else None,
                                    'accel': bool(sdl.SDL_GameControllerHasSensor(handle, 1)),
                                    'gyro': bool(sdl.SDL_GameControllerHasSensor(handle, 2))})
            finally:
                sdl.SDL_GameControllerClose(handle)
        return {'available': True, 'joysticks': sdl.SDL_NumJoysticks(), 'controllers': controllers}
    finally:
        sdl.SDL_Quit()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--vendor', default='37d7')
    parser.add_argument('--text', action='store_true')
    args = parser.parse_args()
    report = {'classification': 'read-only capability report; no motor/config/audio',
              'hidraw_candidates': candidates(),
              'evdev': summarize_input(args.vendor),
              'sdl': sdl_sensors()}
    gyro = any(c.get('gyro') for c in report['sdl'].get('controllers', []))
    report['gyro_available_to_moonlight'] = gyro
    report['note'] = ('SDL exposes gyro; Moonlight can forward motion if the host requests it'
                      if gyro else
                      'No SDL gyro: Moonlight cannot forward motion for this controller/mode as-is')
    if args.text:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
