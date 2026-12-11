# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic DualSense effect decoding; no device or motor access."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from adaptive_trigger_map import effect_intensity, trigger_sample, map_trigger_event
from safety_limits import SAMPLE_CAP  # noqa: E402


def payload(kind, values):
    return bytes(values).ljust(10, b'\0')


class Mapping(unittest.TestCase):
    def test_off_withdraw_and_debug_are_silent(self):
        for kind in (0x00,0x05,0xfc,0xfd,0xfe):
            self.assertEqual(effect_intensity(kind,bytes(10))['level'],0.)

    def test_feedback_position_and_strength_fields(self):
        result=effect_intensity(0x01,payload(0x01,[128,128]))
        self.assertEqual(result['character'],'resistance')
        self.assertAlmostEqual(result['level'],128/255)
        self.assertEqual(result['start_position'],128)
        self.assertEqual(result['frequency_hz'],85)
        # Type 0x01 retains firmware's low-force nonzero floor at strength zero.
        self.assertEqual(effect_intensity(0x01,bytes(10))['level'],1/8)

    def test_pulse_and_reversed_velocity_impulse(self):
        zero=effect_intensity(0x02,bytes(10))
        self.assertEqual(zero['character'],'pulse')
        self.assertEqual(zero['level'],1/8)
        effect=payload(0x02,[40,20,255])
        result=effect_intensity(0x02,effect)
        self.assertEqual(result['character'],'velocity_impulse')
        self.assertEqual(result['level'],1.)

    def test_simple_vibration_uses_frequency_amplitude_position_order(self):
        result=effect_intensity(0x06,payload(0x06,[125,63,128]))
        self.assertEqual((result['frequency_hz'],result['start_position']),(125,128))
        self.assertEqual(result['level'],1.)
        self.assertAlmostEqual(effect_intensity(0x06,payload(0x06,[80,32,10]))['level'],32/63)
        self.assertEqual(effect_intensity(0x06,payload(0x06,[0,63,0]))['character'],'invalid')

    def test_limited_effect_fields_and_ranges(self):
        result=effect_intensity(0x11,payload(0x11,[3,7]))
        self.assertEqual(result['start_position'],3)
        self.assertEqual(result['level'],.7)
        self.assertEqual(effect_intensity(0x11,payload(0x11,[3,11]))['character'],'invalid')
        result=effect_intensity(0x12,payload(0x12,[32,72,5]))
        self.assertAlmostEqual(result['level'],.5)
        self.assertEqual((result['start_position'],result['end_position']),(32,72))
        self.assertEqual(effect_intensity(0x12,payload(0x12,[0,255,255]))['character'],'invalid')

    def test_feedback_multi_position_uses_only_active_packed_zones(self):
        mask=(1<<2)|(1<<3)
        packed=(0<<6)|(7<<9)  # zone2=1/8, zone3=1
        data=mask.to_bytes(2,'little')+packed.to_bytes(4,'little')+bytes(4)
        result=effect_intensity(0x21,data)
        self.assertEqual(result['active_zones'],[2,3])
        self.assertEqual(result['zone_levels'],[1/8,1.])
        self.assertEqual(result['level'],1.)
        # Bits outside the ten defined zones are malformed, not strength.
        self.assertEqual(effect_intensity(0x21,(1<<12).to_bytes(2,'little')+bytes(8))['character'],'invalid')

    def test_weapon_bow_gallop_machine_types_are_distinct(self):
        weapon_mask=(1<<2)|(1<<4)
        weapon=effect_intensity(0x25,weapon_mask.to_bytes(2,'little')+bytes([7])+bytes(7))
        self.assertEqual((weapon['character'],weapon['level']),('weapon',1.))
        bow_mask=(1<<1)|(1<<5)
        bow=effect_intensity(0x22,bow_mask.to_bytes(2,'little')+bytes([3|(6<<3)])+bytes(7))
        self.assertEqual(bow['character'],'break')
        self.assertAlmostEqual(bow['draw_level'],4/8)
        self.assertAlmostEqual(bow['level'],7/8)
        zones=(1<<2)|(1<<3)
        gallop=effect_intensity(0x23,zones.to_bytes(2,'little')+bytes([2|(1<<3),30])+bytes(6))
        self.assertEqual(gallop['character'],'gallop')
        self.assertEqual(gallop['feet'],[1,2])
        machine=effect_intensity(0x27,zones.to_bytes(2,'little')+bytes([1|(5<<3),40,10])+bytes(5))
        self.assertEqual(machine['character'],'machine')
        self.assertEqual(machine['period'],1.)
        self.assertEqual(effect_intensity(0x23,zones.to_bytes(2,'little')+bytes([2|(5<<3),30])+bytes(6))['character'],'invalid')

    def test_trigger_vibration_frequency_and_zone_mask(self):
        mask=(1<<1)|(1<<4);packed=(2<<3)|(6<<12)
        data=mask.to_bytes(2,'little')+packed.to_bytes(4,'little')+bytes(2)+bytes([90,0])
        effect=effect_intensity(0x26,data)
        self.assertEqual(effect['character'],'vibration')
        self.assertEqual(effect['frequency_hz'],90)
        self.assertEqual(effect['active_zones'],[1,4])
        self.assertAlmostEqual(effect['level'],7/8)
        self.assertEqual(effect_intensity(0x26,data[:8]+bytes([0,0]))['character'],'invalid')

    def test_simple_event_validity_and_binary_gate(self):
        left=payload(0x21,[0,1])
        result=map_trigger_event(0x08,0x01,left.hex(),0x01,bytes(10).hex(),left_pressed=True)
        self.assertGreater(result['left']['trigger_sample'],0)
        self.assertEqual(result['right']['trigger_sample'],0.)
        released=map_trigger_event(0x08,0x01,left.hex(),0x01,bytes(10).hex())
        self.assertEqual(released['left']['trigger_sample'],0.)
        invalid=map_trigger_event(0,0x21,bytes(10).hex(),0x21,bytes(10).hex())
        self.assertEqual(invalid['left']['character'],'invalid')

    def test_payload_and_parameter_validation(self):
        for kind,data in ((256,bytes(10)),(-1,bytes(10)),(0x21,bytes(9)),(0x26,bytes(11))):
            with self.assertRaises(ValueError):effect_intensity(kind,data)
        with self.assertRaises(ValueError):map_trigger_event(256,0,bytes(10).hex(),0,bytes(10).hex())
        with self.assertRaises(ValueError):map_trigger_event(8,0,'not-hex',0,bytes(10).hex(),left_pressed=1)
        for level,cap in ((float('nan'),.1),(1.1,.1),(.5,SAMPLE_CAP*1.1),(.5,float('inf'))):
            with self.assertRaises(ValueError):trigger_sample(level,cap)

    def test_supported_effect_golden_matrix(self):
        # Synthetic golden vectors mirrored from the OpenFlydigi decoder. They
        # protect type/field parsing only, not an assertion about feel.
        packed=(3 << (3*2)) | (7 << (3*4))
        mask=(1<<2)|(1<<4)
        vectors=[
            (0x01,bytes([3,128])+bytes(8),'resistance',128/255,85),
            (0x02,bytes([16,64,128])+bytes(7),'break',128/255,95),
            (0x06,bytes([125,32,4])+bytes(7),'vibration',32/63,125),
            (0x11,bytes([2,5])+bytes(8),'resistance',.5,85),
            (0x12,bytes([32,72,7])+bytes(7),'break',.7,95),
            (0x21,mask.to_bytes(2,'little')+packed.to_bytes(4,'little')+bytes(4),
             'resistance',1.,85),
            (0x22,mask.to_bytes(2,'little')+bytes([0x37])+bytes(7),
             'break',7/8,95),
            (0x25,mask.to_bytes(2,'little')+bytes([7])+bytes(7),
             'weapon',1.,95),
            (0x26,mask.to_bytes(2,'little')+packed.to_bytes(4,'little')+bytes([0,0,90,0]),
             'vibration',1.,90),
            (0x23,mask.to_bytes(2,'little')+bytes([1|(0<<3),30])+bytes(6),
             'gallop',1/7,30),
            (0x27,mask.to_bytes(2,'little')+bytes([1|(5<<3),40,10])+bytes(5),
             'machine',5/7,40),
        ]
        for kind,payload,character,level,frequency in vectors:
            with self.subTest(effect=hex(kind)):
                result=effect_intensity(kind,payload)
                self.assertEqual(result['character'],character)
                self.assertAlmostEqual(result['level'],level)
                self.assertEqual(result['frequency_hz'],frequency)
        for kind,payload,_,_,_ in vectors:
            with self.subTest(truncated=hex(kind)),self.assertRaises(ValueError):
                effect_intensity(kind,payload[:-1])


    def test_ghost_of_tsushima_observed_event_previews_as_off(self):
        # Real captured event: valid_flags=12, both type 0x05, all-zero payloads.
        preview=map_trigger_event(12,0x05,bytes(10).hex(),0x05,bytes(10).hex(),left_pressed=True,right_pressed=True)
        self.assertEqual(preview['left']['character'],'off')
        self.assertEqual(preview['right']['character'],'off')
        self.assertEqual(preview['left']['trigger_sample'],0.)

    def test_observer_preview_shape_matches_fields(self):
        # Observer stores character/level/frequency_hz/trigger_sample per side.
        mask=(1<<1)|(1<<3)
        payload=(mask.to_bytes(2,'little')+(3<<6).to_bytes(4,'little')+bytes([0,0,120,0])).hex()
        preview=map_trigger_event(8,0x26,payload,0x00,bytes(10).hex(),left_pressed=True)
        self.assertEqual(preview['left']['character'],'vibration')
        self.assertEqual(preview['left']['frequency_hz'],120)
        self.assertGreater(preview['left']['trigger_sample'],0)
        self.assertIn('level',preview['left'])


if __name__=='__main__':
    unittest.main()
