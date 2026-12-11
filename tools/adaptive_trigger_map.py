#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline DualSense adaptive-effect preview as APEX trigger vibration.

Field layouts follow OpenFlydigi's fixed ds5_trigger_waveform.py decoder and
Nielk1's MIT TriggerEffectGenerator. APEX 6 exposes trigger vibration, not
variable resistance: effects are approximated as a held vibration level. This
is not a carrier/waveform renderer and does not reproduce position, resistance,
break impulses or DualSense feel. Unknown/malformed effects are silent.
"""
import math

QUIET = frozenset((0x00, 0x05, 0xFC, 0xFD, 0xFE))


def _base(kind, character, level=0.0, frequency=None, **extra):
    return {'effect_type':kind,'character':character,'level':max(0.,min(1.,level)),
            'frequency_hz':frequency,**extra}


def _zone_pair(mask, low, high):
    allowed=sum(1 << i for i in range(low,high+1))
    if mask & ~allowed:return None
    zones=[i for i in range(low,high+1) if mask & (1<<i)]
    return zones if len(zones)==2 and mask==((1<<zones[0])|(1<<zones[1])) else None


def _position(byte):
    # Wire position is 0..255; expose a coarse 0..9 zone for the binary switch.
    return {'start_position':byte,'start_zone':byte*10//256}


def effect_intensity(effect_type,payload):
    if type(effect_type) is not int or not 0<=effect_type<=0xff:
        raise ValueError('effect_type must be a byte')
    if not isinstance(payload,(bytes,bytearray)) or len(payload)!=10:
        raise ValueError('payload must be 10 bytes')
    p=bytes(payload)
    if effect_type in QUIET:return _base(effect_type,'off')

    # Simple Feedback: byte0 start position, byte1 force (zero retains a small force).
    if effect_type==0x01:
        return _base(effect_type,'resistance',max(1/8,p[1]/255),85,**_position(p[0]))
    # Simple Weapon/Pulse: start,end,force. Reversed endpoints encode a
    # velocity-dependent break; expose the approximation but not false travel.
    if effect_type==0x02:
        if p[:3]==bytes(3):return _base(effect_type,'pulse',1/8,95,start_position=0,end_position=0)
        if p[0]>p[1]:return _base(effect_type,'velocity_impulse',1.,95,start_position=p[1],end_position=p[1])
        return _base(effect_type,'break',p[2]/255,95,start_position=p[0],end_position=p[1])
    # Simple Vibration: frequency, amplitude0..63, start position.
    if effect_type==0x06:
        if p[0]==0 or p[1]>63:return _base(effect_type,'invalid')
        return _base(effect_type,'vibration',p[1]/63,p[0],**_position(p[2]))
    # Limited feedback: start position, strength0..10.
    if effect_type==0x11:
        if p[1]>10:return _base(effect_type,'invalid')
        return _base(effect_type,'resistance',p[1]/10,85,**_position(p[0]))
    # Limited weapon: positions and strength0..10 with the firmware range guard.
    if effect_type==0x12:
        if not (p[0]>=16 and p[0]<=p[1]<=p[0]+100 and p[2]<=10):return _base(effect_type,'invalid')
        return _base(effect_type,'break',p[2]/10,95,start_position=p[0],end_position=p[1])

    # Packed multi-position feedback/vibration. Zero in an active 3-bit field is 1/8.
    if effect_type in (0x21,0x26):
        mask=int.from_bytes(p[:2],'little')
        if mask & ~0x3ff or not mask:return _base(effect_type,'invalid')
        zones=[i for i in range(10) if mask&(1<<i)]
        packed=int.from_bytes(p[2:6],'little')
        levels=[(1+((packed>>(3*i))&7))/8 for i in zones]
        frequency=p[8] if effect_type==0x26 else 85
        if effect_type==0x26 and frequency==0:return _base(effect_type,'invalid')
        return _base(effect_type,'resistance' if effect_type==0x21 else 'vibration',max(levels),frequency,
                     start_zone=min(zones),end_zone=max(zones),active_zones=zones,zone_levels=levels)

    # Bow/Pulse-snap: exactly two positions in the permitted range; p2 low3
    # bits are draw strength and bits3..5 are snap strength.
    if effect_type==0x22:
        mask=int.from_bytes(p[:2],'little');zones=_zone_pair(mask,0,8)
        if not zones:return _base(effect_type,'invalid')
        return _base(effect_type,'break',(((p[2]>>3)&7)+1)/8,95,start_position=zones[0]*256//10,
                     end_position=zones[1]*256//10,draw_level=((p[2]&7)+1)/8)
    # Weapon: exactly two positions 2..8; p2 low3 bits encode strength-1.
    if effect_type==0x25:
        mask=int.from_bytes(p[:2],'little');zones=_zone_pair(mask,2,8)
        if not zones:return _base(effect_type,'invalid')
        return _base(effect_type,'weapon',((p[2]&7)+1)/8,95,start_zone=zones[0],end_zone=zones[1])

    # Gallop/Machine: exactly two zones 0..9, packed low/high levels and rate.
    if effect_type in (0x23,0x27):
        mask=int.from_bytes(p[:2],'little');zones=_zone_pair(mask,0,9)
        if not zones or p[3]==0:return _base(effect_type,'invalid')
        low,high=p[2]&7,(p[2]>>3)&7
        if effect_type==0x27:
            return _base(effect_type,'machine',max(low,high)/7,p[3],start_zone=zones[0],
                         end_zone=zones[1],period=p[4]/10)
        if high>=low:return _base(effect_type,'invalid')
        return _base(effect_type,'gallop',max(low,high)/7,p[3],start_zone=zones[0],
                     end_zone=zones[1],feet=[high,low])
    return _base(effect_type,'unsupported')


from safety_limits import SAMPLE_CAP


def trigger_sample(level,trigger_cap=SAMPLE_CAP):
    if type(level) not in (int,float) or isinstance(level,bool) or not math.isfinite(level) or not 0<=level<=1:
        raise ValueError('level must be finite and within 0..1')
    if type(trigger_cap) not in (int,float) or isinstance(trigger_cap,bool) or not math.isfinite(trigger_cap) or not 0<trigger_cap<=SAMPLE_CAP:
        raise ValueError('trigger cap must be finite and within (0, %s]' % SAMPLE_CAP)
    return round(level*trigger_cap,6)


def map_trigger_event(valid_flags,left_type,left_hex,right_type,right_hex,trigger_cap=SAMPLE_CAP,
                      *,left_pressed=False,right_pressed=False):
    if type(valid_flags) is not int or not 0<=valid_flags<=255:raise ValueError('valid_flags must be a byte')
    if type(left_pressed) is not bool or type(right_pressed) is not bool:raise ValueError('press state must be boolean')
    result={}
    for side,bit,kind,encoded,pressed in (('left',8,left_type,left_hex,left_pressed),
                                         ('right',4,right_type,right_hex,right_pressed)):
        if not valid_flags&bit:
            result[side]=_base(kind,'invalid',trigger_sample=0.)
            continue
        if not isinstance(encoded,str) or len(encoded)!=20 or any(c not in '0123456789abcdefABCDEF' for c in encoded):
            raise ValueError('effect payload hex must encode exactly 10 bytes')
        info=effect_intensity(kind,bytes.fromhex(encoded))
        # APEX 6 microswitch mode is binary: released=0, pressed=full travel.
        info['binary_gate']='pressed' if pressed else 'released'
        info['trigger_sample']=trigger_sample(info['level'],trigger_cap) if pressed else 0.
        result[side]=info
    return result
