cmake_minimum_required(VERSION 3.20)
project(FlydigiXHapticsBringup LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
include(CTest)
set(BRINGUP_BUILD_TESTING ${BUILD_TESTING})
set(BUILD_TESTING OFF)
add_subdirectory(reference/ApexSenseBridge-Linux reference-build EXCLUDE_FROM_ALL)
set(BUILD_TESTING ${BRINGUP_BUILD_TESTING})
add_library(identity_probe STATIC src/IdentityProbe.cpp)
target_include_directories(identity_probe PUBLIC src)
target_link_libraries(identity_probe PUBLIC asb_core)
target_compile_options(identity_probe PRIVATE -Wall -Wextra -Wpedantic)
add_executable(apex6-inspect src/InspectMain.cpp)
target_link_libraries(apex6-inspect PRIVATE identity_probe)
target_compile_options(apex6-inspect PRIVATE -Wall -Wextra -Wpedantic)
add_executable(rumble-tap src/FeedbackTapMain.cpp)
target_link_libraries(rumble-tap PRIVATE asb_core)
target_compile_options(rumble-tap PRIVATE -Wall -Wextra -Wpedantic)
find_package(Python3 COMPONENTS Interpreter REQUIRED)
if(BUILD_TESTING)
  add_executable(identity-probe-tests tests/identity_probe.cpp)
  target_link_libraries(identity-probe-tests PRIVATE identity_probe)
  add_test(NAME inspect_identity_only COMMAND identity-probe-tests)
  find_package(Python3 COMPONENTS Interpreter REQUIRED)
  add_test(NAME inspect_cli_json COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/inspect_cli.py $<TARGET_FILE:apex6-inspect>)
  add_test(NAME probe_safety_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_probe_safety.py)
  add_test(NAME live_grip_safety_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_live_grip.py)
  add_test(NAME native_rumble_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_native_rumble.py)
  add_test(NAME native_overlay_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_native_overlay.py)
  add_test(NAME trigger_route_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_trigger_route.py)
  add_test(NAME trigger_probe_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_trigger_probe.py)
  add_test(NAME pressure_mix_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_pressure_mix.py)
  add_test(NAME supervisor_classifier_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_supervisor.py)
  add_test(NAME supervisor_sessions_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_supervisor_session.py)
  add_test(NAME output_lease_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_output_owner.py)
  add_test(NAME runtime_manager_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_runtime_manager.py)
  add_test(NAME log_rotate_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_log_rotate.py)
  add_test(NAME render_matrix_parse_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_render_matrix.py)
  add_test(NAME auto_gain_parse_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_auto_gain.py)
  add_test(NAME duty_guard_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_duty_guard.py)
  add_test(NAME dynamics_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_dynamics.py)
  add_test(NAME controller_selection_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_controller_selection.py)
  add_test(NAME pcm_mapping_stats_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_pcm_soft_shaping.py)
  add_test(NAME pcm_runtime_dynamics_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_live_grip_pcm.py)
  add_test(NAME haptic_quality_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_haptic_quality.py)
  add_test(NAME hid_writer_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_hid_writer.py)
  add_test(NAME voice_gate_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_voice_gate.py)
  add_test(NAME vad_simulated COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_vad.py)
  add_test(NAME voice_strong_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_voice_strong.py)
  add_test(NAME voice_detector_source_guard_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_voice_detector.py)
  add_test(NAME voice_evaluation_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_voice_evaluation.py)
  add_test(NAME settings_ui_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_settings_ui.py)
  add_test(NAME settings_service_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_settings_service.py)
  add_test(NAME moonlight_feedback_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_moonlight_feedback.py)
  add_test(NAME moonlight_observation_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_moonlight_observation.py)
  add_test(NAME moonlight_pcm_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_moonlight_pcm.py)
  add_test(NAME moonlight_observer_timing_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_observer_timing.py)
  add_test(NAME haptic_pcm_record_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_haptic_pcm_record.py)
  add_test(NAME haptic_pcm_stress_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_haptic_pcm_stress.py)
  add_test(NAME pcm_mapping_analysis_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_pcm_mapping_analysis.py)
  add_test(NAME baseline_management_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_baseline_manager.py)
  add_test(NAME audio_sources_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_audio_sources.py)
  add_test(NAME run_diagnostics_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_run_diagnostics.py)
  add_test(NAME check_controller_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_check_controller.py)
  add_test(NAME adaptive_trigger_map_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_adaptive_trigger_map.py)
  add_test(NAME summarize_observation_offline COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_summarize_observation.py)
  add_test(NAME feedback_tap_offline COMMAND rumble-tap --offline-selftest)
  add_test(NAME feedback_tap_requires_explicit_create COMMAND rumble-tap --seconds 1)
  set_tests_properties(feedback_tap_requires_explicit_create PROPERTIES WILL_FAIL TRUE)
endif()
