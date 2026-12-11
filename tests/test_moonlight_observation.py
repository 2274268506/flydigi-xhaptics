# SPDX-License-Identifier: GPL-3.0-or-later
"""Small synthetic source guards; no SDL, real checkout or controller access."""
from pathlib import Path
import hashlib
import json
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from prepare_moonlight_observation import guard_gamepad, guard_dualsense, guard_steam, insert_guard, guard_input
from moonlight_observe import checked_client, client_command, preflight


class ObservationGuards(unittest.TestCase):
    def test_capability_probes_only_run_in_unselected_branch(self):
        original=('void input_before(){}\n        hapticCaps = 0;\n'
            '#if SDL_VERSION_ATLEAST(2,0,18)\nSDL_GameControllerHasRumble(controller);\n'
            '#else\nSDL_GameControllerRumble(controller, 1, 1, 1);\n#endif\n'
            '        mapping = SDL_GameControllerMapping(state->controller);\nvoid input_after(){}\n')
        result=guard_gamepad(original)
        self.assertIn('if (xhaptics_feedback::suppresses(state->index))',result)
        self.assertLess(result.index('} else {'),result.index('SDL_GameControllerRumble(controller, 1, 1, 1)'))
        self.assertIn('void input_before(){}',result);self.assertIn('void input_after(){}',result)
        with self.assertRaises(ValueError):guard_gamepad(original.replace('SDL_GameControllerRumble','new_rumble'))

    def test_dualsense_attach_blocked_before_output_creation_and_callbacks_guarded(self):
        original=('bool DualSenseHaptics::attach(unsigned slot, SDL_GameController* controller) {'
            'openAlsaUsb(controller,0);return openDualSenseBluetoothOutput(controller);}\n'
            'void DualSenseHaptics::receive(uint16_t slot, uint32_t sequence, const uint8_t* pcm, uint16_t frames) {'
            'registry[slot]->receive(sequence,pcm,frames);}\n'
            'void DualSenseHaptics::receiveSpeaker(uint16_t slot, uint64_t owner, uint32_t generation, '
            'uint32_t sequence, uint64_t samplePosition, uint16_t flags, const uint8_t *pcm, uint16_t frames) {'
            'registry[slot]->receiveSpeaker(owner,generation,sequence,samplePosition,flags,pcm,frames);}\n'
            '#else\nbool DualSenseHaptics::attach(unsigned,SDL_GameController*) {return false;}\n')
        result=guard_dualsense(original)
        self.assertLess(result.index('suppresses(slot)'),result.index('openAlsaUsb'))
        self.assertLess(result.index('"pcm_blocked"'),result.index('registry[slot]->receive('))
        self.assertLess(result.index('"speaker_blocked"'),result.index('registry[slot]->receiveSpeaker('))
        self.assertIn('bool DualSenseHaptics::attach(unsigned,SDL_GameController*) {return false;}',result)
        with self.assertRaises(ValueError):guard_dualsense(result)
        with self.assertRaises(ValueError):guard_dualsense(original.replace('uint32_t sequence','uint64_t sequence',1))

    def test_steam_feedback_guarded_without_modifying_input(self):
        original=('void untouched_input(){}\n'
            'void SteamControllerHost::clSteamHaptic(uint16_t controllerNumber, uint8_t length, const uint8_t* report) {'
            'entry.link->steamHaptic(report,length,0,0);}\n'
            'void SteamControllerHost::clSteamSettings(uint16_t controllerNumber, uint8_t command, uint8_t count, const uint8_t* triples) {'
            'entry.link->hostSettings(command,count,triples,0,0);}\n'
            'bool SteamControllerHost::rumble(uint16_t controllerNumber, uint16_t lowFreqMotor, uint16_t highFreqMotor) {'
            'return entry.link->rumble(lowFreqMotor,highFreqMotor,0,0);}\n')
        result=guard_steam(original)
        self.assertIn('void untouched_input(){}',result)
        self.assertIn('"steam_blocked"',result);self.assertIn('"settings_blocked"',result)
        self.assertLess(result.index('return true;'),result.index('entry.link->rumble('))
        with self.assertRaises(ValueError):guard_steam(original.replace('entry.link->steamHaptic','entry.link->newWrite'))

    def test_unknown_signature_or_ownership_refused(self):
        with self.assertRaises(ValueError):insert_guard('void X::f(int other){}','X::f','int expected','\nreturn;',[])
        with self.assertRaises(ValueError):insert_guard('void X::f(int expected){changed();}','X::f','int expected','\nreturn;',[r'original\('])

    def test_observation_command_has_guard_mode_without_stream_or_virtual_input(self):
        command=client_command(Path('/fixture/moonlight'),Path('/private/feedback.sock'),0)
        self.assertIn('XHAPTICS_FEEDBACK_OBSERVE_ONLY=1',command)
        self.assertIn('XHAPTICS_FEEDBACK_PLAYER=0',command)
        self.assertEqual(command[-1],'/fixture/moonlight')
        self.assertNotIn('stream',command)
        self.assertNotIn('--run',command)
        with self.assertRaises(ValueError):client_command(Path('/client'),Path('/socket'),-1)

    def test_observer_refuses_stale_or_unguarded_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'client';binary.write_bytes(b'fixture-binary')
            manifest=root/'build.json'
            record={'observation_guards':True,'binary_sha256':hashlib.sha256(binary.read_bytes()).hexdigest()}
            manifest.write_text(json.dumps(record))
            self.assertEqual(checked_client(binary,manifest),binary)
            binary.write_bytes(b'other binary')
            with self.assertRaises(ValueError):checked_client(binary,manifest)

    def test_pcm_capability_is_separate_and_lifecycle_reset_not_physical_backend(self):
        original=('void input_before(){}\n        hapticCaps = 0;\n'
            'SDL_GameControllerHasRumble(controller);\nSDL_GameControllerRumble(controller, 1, 1, 1);\n'
            '        mapping = SDL_GameControllerMapping(state->controller);\n'
            '    if (state->hapticsAttached) capabilities |= LI_CCAP_HAPTICS_PCM;\n'
            '            if (state->hapticsAttached) DualSenseHaptics::detach(state->index);\n')
        patched=guard_gamepad(original,pcm=True)
        self.assertIn('state->hapticsAttached || xhaptics_feedback::registerPcmSlot(state->index, state->jsId)',patched)
        self.assertIn('unregisterPcmSlot(state->index, state->jsId)',patched)
        self.assertNotIn('hapticsAttached = true',patched)
        session='void start(){\n    DualSenseHaptics::resetSpeakerGenerationFloor();\n}\nSdlInputHandler::~SdlInputHandler()\n{cleanup();}\n'
        result=guard_input(session)
        self.assertEqual(result.count('resetPcmObservation();'),2)
        self.assertIn('cleanup();',result)

    def test_reset_precedes_joystick_init_in_constructor_guard(self):
        # Arrival (which registers the PCM slot) is synthesized after joystick
        # init. The generated reset must land BEFORE that init so registration
        # is not wiped on the same construction.
        session=('SdlInputHandler::SdlInputHandler()\n{\n'
                 '    DualSenseHaptics::resetSpeakerGenerationFloor();\n'
                 '    SDL_InitSubSystem(SDL_INIT_JOYSTICK);\n'
                 '    SDL_InitSubSystem(SDL_INIT_GAMECONTROLLER);\n'
                 '}\nSdlInputHandler::~SdlInputHandler()\n{cleanup();}\n')
        result=guard_input(session)
        reset=result.index('resetPcmObservation();')
        joystick=result.index('SDL_InitSubSystem(SDL_INIT_JOYSTICK)')
        self.assertLess(reset,joystick)
        with self.assertRaises(ValueError):guard_input('unknown lifecycle')
        command=client_command(Path('/client'),Path('/socket'),0,pcm=True)
        self.assertIn('XHAPTICS_FEEDBACK_PCM_OBSERVE=1',command)
        self.assertNotIn('XHAPTICS_FEEDBACK_PCM_OBSERVE=1',client_command(Path('/client'),Path('/socket'),0))

    def test_pcm_build_attestation_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'client';binary.write_bytes(b'test')
            manifest=root/'build.json'
            record={'observation_guards':True,'binary_sha256':hashlib.sha256(b'test').hexdigest()}
            manifest.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError,'PCM capability'):checked_client(binary,manifest,pcm=True)
            record['pcm_observation_capability']=True;manifest.write_text(json.dumps(record))
            self.assertEqual(checked_client(binary,manifest,pcm=True),binary)

    def test_diagnostic_command_and_build_capability_are_explicit(self):
        command=client_command(Path('/client'),Path('/socket'),0,pcm=True,diagnostics=True)
        self.assertIn('XHAPTICS_FEEDBACK_PCM_DIAGNOSTICS=1',command)
        self.assertFalse(any('RECORD_SECONDS' in value for value in command))
        self.assertNotIn('XHAPTICS_FEEDBACK_PCM_DIAGNOSTICS=1',
                         client_command(Path('/client'),Path('/socket'),0,pcm=True))
        with self.assertRaises(ValueError):client_command(Path('/client'),Path('/socket'),0,diagnostics=True)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'client';binary.write_bytes(b'test')
            manifest=root/'build.json'
            record={'observation_guards':True,'pcm_observation_capability':True,
                    'binary_sha256':hashlib.sha256(b'test').hexdigest()}
            manifest.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError,'rejection diagnostics'):
                checked_client(binary,manifest,pcm=True,diagnostics=True)
            record['pcm_diagnostics_capability']=True;manifest.write_text(json.dumps(record))
            self.assertEqual(checked_client(binary,manifest,pcm=True,diagnostics=True),binary)
            record['observation_guards']=False;manifest.write_text(json.dumps(record))
            with self.assertRaises(ValueError):checked_client(binary,manifest)

    def test_preflight_validates_without_socket_lease_or_client(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'client';binary.write_bytes(b'preflight-fixture')
            manifest=root/'build.json'
            record={'observation_guards':True,'pcm_observation_capability':True,
                    'pcm_recording_capability':True,'pcm_diagnostics_capability':True,
                    'binary_sha256':hashlib.sha256(b'preflight-fixture').hexdigest()}
            manifest.write_text(json.dumps(record))
            result=preflight(binary,manifest,0,pcm=True,record_seconds=5,diagnostics=True)
        self.assertTrue(result['ok'])
        self.assertIn('no socket, no lease, no client, no motor',result['scope'])
        self.assertEqual(result['requested_capabilities'],
                         ['observe_guards','pcm_observation','pcm_recording','pcm_diagnostics'])
        self.assertIn('XHAPTICS_FEEDBACK_PCM_RECORD_SECONDS=5',result['command_template'])
        self.assertIn('XHAPTICS_FEEDBACK_PCM_DIAGNOSTICS=1',result['command_template'])
        self.assertTrue(any('summarize_observation.py' in line for line in result['checklist']))
        # The representative socket must never be created by preflight.
        socket_value=next(v.split('=',1)[1] for v in result['command_template']
                          if v.startswith('XHAPTICS_FEEDBACK_SOCKET='))
        self.assertIn('PREFLIGHT',socket_value)
        self.assertFalse(Path(socket_value).exists())

    def test_preflight_rejects_missing_capability_and_bad_combo(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'client';binary.write_bytes(b'x')
            manifest=root/'build.json'
            record={'observation_guards':True,'pcm_observation_capability':True,
                    'binary_sha256':hashlib.sha256(b'x').hexdigest()}
            manifest.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError,'rejection diagnostics'):
                preflight(binary,manifest,0,pcm=True,diagnostics=True)
            with self.assertRaises(ValueError):
                preflight(binary,manifest,0,pcm=False,diagnostics=True)
            with self.assertRaises(ValueError):
                preflight(binary,manifest,0,pcm=False,record_seconds=2)


if __name__=='__main__':unittest.main()
