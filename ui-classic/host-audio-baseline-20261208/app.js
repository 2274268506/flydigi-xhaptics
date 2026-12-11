// SPDX-License-Identifier: GPL-3.0-or-later
'use strict';
const $ = id => document.getElementById(id);
const incomingToken = new URLSearchParams(location.hash.slice(1)).get('token');
let token = incomingToken || '';
try {
  if (incomingToken) sessionStorage.setItem('flydigi-settings-token', incomingToken);
  else token = sessionStorage.getItem('flydigi-settings-token') || '';
} catch (_) { /* Restricted storage still allows the initial token-bearing link. */ }
history.replaceState(null, '', location.pathname); // keep the token in memory, out of copied links
const fields = ['name', 'preset', 'auto_gain', 'gain', 'default_seconds', 'grip_output', 'trigger_output',
  'trigger_preset', 'trigger_gain', 'trigger_mode', 'pressure_linked', 'duty_guard', 'voice_vad',
  'audio_source_mode', 'playback_application_name', 'audio_node_name', 'audio_target_serial',
  'native_rumble_mode', 'native_rumble_gain', 'peak_shaping', 'voice_filter_profile'];
const booleans = new Set(['grip_output', 'trigger_output', 'pressure_linked', 'duty_guard', 'voice_vad']);
const numerics = new Set(['gain', 'trigger_gain', 'default_seconds', 'audio_target_serial', 'native_rumble_gain']);
const presetNames = {'hpss-balanced':'纯净颗粒 · 均衡', 'hpss-full-texture':'全频纹理',
  'hpss-rounded':'柔和圆润', 'hpss-sensitive':'灵敏', 'hpss-sharp':'锐利',
  'hpss-punch':'均衡冲击', 'hpss-vehicle':'载具', 'default':'标准', 'responsive':'灵敏', 'stable':'平稳'};
let state, selected, dirty = false, busy = false;
let runtimeState = null, runtimeKnown = false, runtimeBusy = false, runtimeSequence = 0;
let baselinePreview = null;
function baselineBlocked() {
  if (baselinePreview) return !baselinePreview.diff.matches;
  const same = selected && runtimeState?.profile_id === selected.id && runtimeState.profile_revision === selected.revision;
  const error = runtimeState?.latest_cycle_result?.error || '';
  return !!(same &&
    (error.includes('Device state changed') || error.includes('configuration state changed') || error.includes('RAM differs from baseline')));
}
let audioNodes = [];
let audioSourcesError = '';
const selectedProfileKey = 'flydigi-settings-selected-profile';
let workspaceView = 'tune';
const viewNames = {tune:'声音与震感',processing:'过滤与保护',device:'设备与基线',diagnostics:'运行诊断'};

function setWorkspaceView(view, remember=true) {
  if (!Object.hasOwn(viewNames,view)) view='tune';
  workspaceView=view;
  for (const panel of document.querySelectorAll('[data-workspace-panel]')) panel.hidden=panel.dataset.workspacePanel!==view;
  for (const button of $('workspace-tabs').querySelectorAll('[data-view]')) button.setAttribute('aria-pressed',String(button.dataset.view===view));
  $('settings').dataset.view=view;
  if(remember)try{sessionStorage.setItem('flydigi-workspace-view',view);}catch(_){}
}
function mountWorkspace() {
  const form=$('settings'),runtime=document.querySelector('.runtime');
  const workbench=document.createElement('div');workbench.className='workbench';runtime.before(workbench);
  const editor=document.createElement('div');editor.className='workspace-editor';
  const rail=document.createElement('aside');rail.className='session-rail';rail.setAttribute('aria-label','运行控制');
  workbench.append(editor,rail);editor.append($('workspace-tabs'),form);rail.append(runtime);
  const panels={};
  for(const [id,name] of Object.entries(viewNames)){
    const panel=document.createElement('section');panel.id='panel-'+id;panel.dataset.workspacePanel=id;
    panel.setAttribute('aria-label',name);panel.className='workspace-panel';panels[id]=panel;
  }
  const identity=form.querySelector('.identity');
  const identityDetails=document.createElement('details');identityDetails.className='profile-identity';
  const identitySummary=document.createElement('summary');identitySummary.textContent='配置名称与文件';
  identity.before(identityDetails);identityDetails.append(identitySummary,identity);
  identityDetails.after(...Object.values(panels));
  const move=(control,target)=>target.append($(control).closest('section.card'));
  move('audio_source_mode',panels.tune);
  const motors=document.createElement('div');motors.className='motor-grid';panels.tune.append(motors);
  move('grip_output',motors);move('trigger_output',motors);move('peak_shaping',panels.tune);
  move('auto_gain',panels.processing);move('voice_filter_profile',panels.processing);
  move('baseline-check',panels.device);move('resource-warnings',panels.device);
  const prototype=$('native_rumble_mode').closest('section.card');
  const archived=document.createElement('details');archived.className='prototype-details card';
  const summary=document.createElement('summary');summary.textContent='原生反馈原型 · 暂不可用';
  archived.append(summary,prototype);panels.device.append(archived);
  panels.diagnostics.append(document.querySelector('.diagnostics'));
  const commands=document.createElement('details');commands.className='command-details';
  const commandSummary=document.createElement('summary');commandSummary.textContent='终端命令与导出';
  $('saved-result').before(commands);commands.append(commandSummary,$('saved-result'));
  for(const button of $('workspace-tabs').querySelectorAll('[data-view]'))button.addEventListener('click',()=>setWorkspaceView(button.dataset.view));
  $('workspace-tabs').hidden=false;
  try{workspaceView=sessionStorage.getItem('flydigi-workspace-view')||'tune';}catch(_){}
  setWorkspaceView(workspaceView,false);
}

function rememberedProfile() {
  let id = '';
  try { id = localStorage.getItem(selectedProfileKey) || ''; } catch (_) { /* Storage may be unavailable. */ }
  return state.profiles.find(record => record.id === id) ||
    state.profiles.find(record => record.id === 'generic-audio-trigger-candidate.json') || state.profiles[0];
}

function populateAudioSources() {
  const system = $('audio_source_mode').value === 'system';
  const chooser = $('audio-source-choice');
  chooser.replaceChildren();
  const nodes = audioNodes.filter(n => system ? n.media_class === 'Audio/Sink' : n.media_class !== 'Audio/Sink');
  let selectedValue = '';
  for (const node of nodes) {
    const option = document.createElement('option');
    option.value = JSON.stringify(node);
    option.textContent = system ? (node.description || node.node) :
      (node.app || '未命名程序') + ' · ' + node.node + ' · 流 ' + node.serial;
    chooser.append(option);
    if (system ? node.node === $('audio_node_name').value :
        node.app === $('playback_application_name').value && node.serial === Number($('audio_target_serial').value)) {
      selectedValue = option.value;
    }
  }
  if (!selectedValue) {
    const option = document.createElement('option'); option.value = '';
    option.textContent = audioSourcesError ? '声音列表不可用，请查看下方提示' : system ?
      ($('audio_node_name').value || (nodes.length ? '请选择输出设备' : '未发现输出设备，请刷新列表')) :
      ($('playback_application_name').value || '请选择声音程序') + '（刷新后请选择具体播放流）';
    // Legacy profiles select by a unique application name. Preserve that policy
    // until the user explicitly picks an instance instead of guessing one.
    option.disabled = system ? !$('audio_node_name').value : false;
    chooser.prepend(option);
  }
  chooser.value = selectedValue;
}
async function refreshAudioSources() {
  try {
    const result = await api('/api/audio-sources');
    if (!Array.isArray(result.nodes)) throw new Error('声音列表格式无效');
    audioNodes = result.nodes; audioSourcesError = '';
    populateAudioSources();
    const sinks = audioNodes.filter(node => node.media_class === 'Audio/Sink').length;
    $('audio-source-status').textContent = '已读取 ' + (audioNodes.length - sinks) + ' 个程序播放流、' + sinks + ' 个输出设备（仅元数据）。';
    renderAudioMetadata();
  } catch (error) {
    audioNodes = [];
    audioSourcesError = error.status === 404 ?
      '当前设置服务版本过旧，不支持声音程序/输出设备接口。请先停止输出，在启动终端 Ctrl+C 退出服务，再运行 bash settings.sh 并使用新链接；只刷新页面不够。' :
      '声音列表不可用：' + error.message;
    populateAudioSources();
    $('audio-source-status').textContent = audioSourcesError;
    renderAudioMetadata();
  }
}
function renderAudioMetadata() {
  if (!selected) return;
  const system = $('audio_source_mode').value === 'system';
  const serial = Number($('audio_target_serial').value);
  const matches = audioNodes.filter(n => system ? n.media_class === 'Audio/Sink' && n.node === $('audio_node_name').value :
    n.media_class !== 'Audio/Sink' && n.app === $('playback_application_name').value && (!serial || serial === n.serial));
  $('playback-state').textContent = '当前编辑的声音来源：' + (system ? '全局输出混音' : $('playback_application_name').value) +
    (matches.length === 1 ? ' · 节点 ' + matches[0].serial : matches.length ? ' · 多个流，请选择具体目标' : ' · 节点未找到，请刷新声音列表') +
    '（仅元数据，不代表有声音或当前运行配置）。';
}

function runtimeButtons() {
  const active = !!runtimeState?.active;
  const blocked = ['external_busy','unavailable'].includes(runtimeState?.phase);
  const ready = runtimeKnown && !runtimeBusy && !busy && !dirty && selected && !active && !blocked && !runtimeState?.closing;
  const overlay = selected?.profile.native_rumble_mode === 'overlay';
  $('native-virtual-confirm-row').hidden = !overlay;
  $('native-virtual-confirm').disabled = active || runtimeBusy;
  $('runtime-start').disabled = !ready || !$('rumble-off-confirm').checked || overlay || baselineBlocked();
  $('runtime-stop').disabled = runtimeBusy || !active || !runtimeState?.can_stop || ['stopping','finishing'].includes(runtimeState.phase);
  $('rumble-off-confirm').disabled = active || runtimeBusy;
  $('runtime-start-hint').textContent = !runtimeKnown ? '运行状态尚未确认，暂不能启动。' : blocked ?
    '输出被其他实例占用或锁不可读，请在原处停止。' : active ? '等待本次会话停止并完成清理后，才能再次启动。' : dirty ?
    '请先保存修改，再启动。' : baselineBlocked() ? '基线不匹配：请到“设备状态与基线”检查差异，确认符合预期后更新；仅检查不会更新。' : !$('rumble-off-confirm').checked ? '请先确认已关闭实体手柄的原生直连震动。' :
    overlay && !$('native-virtual-confirm').checked ? '请确认虚拟手柄反馈路由与临时输入独占。' : '只启动当前已保存的配置。';
  $('runtime-selection').textContent = selected ? '待启动的已保存配置：' + selected.profile.name + (dirty ? '（编辑尚未保存）' : '') : '先选择已保存的配置。';
  if (selected) $('delete-profile').disabled = busy || (active && runtimeState.profile_id === selected.id);
  $('reload-profiles').disabled = busy || runtimeBusy;
  const baselineReady = runtimeKnown && !active && !blocked && !runtimeState?.closing && !busy && !runtimeBusy && selected && !dirty;
  $('baseline-check').disabled = !baselineReady;
  $('baseline-update').disabled = !baselineReady || !baselinePreview?.can_update || !$('baseline-confirm').checked;
}
function renderRuntime(snapshot) {
  runtimeState = snapshot; runtimeKnown = true;
  const labels = {idle:'未启动',starting:'启动中',running:'执行轮次',waiting_stream:'等待 Moonlight 播放流',
    waiting_device:'等待设备重连',settling:'重连后等待校验',cycle_gap:'轮间清理与等待',stopping:'停止中 · 等待清理',
    finishing:'正在结束监督器',stopped:'进程已退出',error:'运行异常退出',external_busy:'其他实例占用',unavailable:'输出锁不可读'};
  $('runtime-phase').textContent = labels[snapshot.phase] || snapshot.phase;
  $('runtime-badge').textContent = snapshot.active ? '持续会话 · ' + (labels[snapshot.phase] || snapshot.phase) : labels[snapshot.phase] || '未启动';
  $('runtime-profile').textContent = snapshot.profile_name ? snapshot.profile_name + ' · profiles/' + snapshot.profile_id +
    ' · 版本 ' + snapshot.profile_revision.slice(0,12) : '本界面尚未启动配置';
  const summary = snapshot.session;
  $('runtime-session').textContent = snapshot.session_id ? snapshot.session_id + ' · 记录 ' + (summary?.cycles_recorded ?? 0) +
    ' / 启动 ' + (summary?.cycles_started ?? 0) + ' 轮' : '—';
  $('runtime-process').textContent = snapshot.phase === 'external_busy' ? '本页面不控制其他实例，请回原界面或终端停止。' :
    snapshot.active ? '本界面托管 PID ' + snapshot.pid + '；会话主机经过约 ' + Math.floor(snapshot.elapsed_seconds || 0) + ' 秒（含等待）' :
    snapshot.returncode !== undefined ? '退出码 ' + snapshot.returncode + ' · ' + (summary?.exit_reason || '结束原因未记录') : '没有本界面托管的进程';
  const log = snapshot.log_tail || '暂无本界面运行日志。';
  if ($('runtime-log').textContent !== log) $('runtime-log').textContent = log;
  const managerError = snapshot.owner_error || snapshot.launch_error || snapshot.manager_error;
  const cycleError = snapshot.latest_cycle_result?.error;
  $('runtime-error').hidden = !(managerError || cycleError);
  $('runtime-error').textContent = managerError || cycleError || '';
  runtimeButtons();
}
async function refreshRuntime() {
  if (runtimeBusy) return;
  const sequence = ++runtimeSequence;
  try {
    const snapshot = await api('/api/runtime');
    if (sequence === runtimeSequence) renderRuntime(snapshot);
  } catch (error) {
    if (sequence !== runtimeSequence) return;
    runtimeKnown = false;
    $('runtime-phase').textContent = '状态不可读';
    $('runtime-error').hidden = false;
    $('runtime-error').textContent = '运行状态读取失败：' + error.message + '。请使用新版服务链接，或在原终端检查进程。';
    runtimeButtons();
  }
}
async function runtimeAction(action) {
  if (runtimeBusy) return;
  if (action === 'start' && (!runtimeKnown || busy || dirty || !selected || !$('rumble-off-confirm').checked)) return;
  if (action === 'stop' && (!runtimeState?.active || !runtimeState.can_stop)) return;
  if (action === 'start' && selected.profile.native_rumble_mode === 'overlay') return;
  if (action === 'start' && baselineBlocked()) return;
  const payload = action === 'start' ? {id:selected.id,expected_revision:selected.revision,rumble_off:true,
    native_virtual_only:$('native-virtual-confirm').checked} : {session_id:runtimeState.session_id};
  runtimeBusy = true; ++runtimeSequence; runtimeButtons();
  $('runtime-phase').textContent = action === 'stop' ? '已请求停止 · 等待清理' : '正在提交启动请求';
  $('runtime-error').hidden = true;
  try {
    const snapshot = await api('/api/runtime/' + action,payload);
    renderRuntime(snapshot);
  } catch (error) {
    $('runtime-error').hidden = false; $('runtime-error').textContent = error.message;
  } finally {runtimeBusy = false; runtimeButtons(); refreshRuntime();}
}
async function pollRuntime() {
  await refreshRuntime();
  setTimeout(pollRuntime,1000);
}
const peak = value => typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(4) : '未知';

async function refreshDiagnostics() {
  const button = $('refresh-diagnostics');
  if (button.disabled) return;
  button.disabled = true;
  $('diagnostics-status').textContent = '正在读取已保存记录和节点元数据…';
  try {
    const data = await api('/api/diagnostics');
    const current = data.current_metadata;
    const playbackText = {unique:'唯一 Moonlight 播放流', absent:'未发现 Moonlight 播放流',
      ambiguous:'存在多个 Moonlight 播放流，启动前需保留唯一目标', unavailable:'无法读取 PipeWire 节点元数据'};
    $('playback-state').textContent = '历史兼容检查：' + playbackText[current.playback.state] +
      (current.playback.state === 'unique' ? ' · serial ' + current.playback.nodes[0].serial : '') +
      '（节点存在不代表正在播放声音）';
    renderAudioMetadata();
    $('device-state').textContent = '当前厂商接口：' + (current.device.error ? '无法枚举' :
      current.device.candidates.length ? current.device.candidates.join('、') : '未找到匹配候选') + '；未查询设备身份。';
    const newest = data.records[0];
    $('run-diagnosis').hidden = !newest;
    $('recent-history').hidden = !data.records.length;
    $('history-body').replaceChildren();
    if (newest) {
      $('diagnosis-title').textContent = newest.diagnosis.title;
      $('run-classification').textContent = newest.recorded_physical_output ? '记录含物理输出写入' : '未记录物理输出';
      $('diagnosis-explanation').textContent = newest.diagnosis.explanation;
      $('diagnosis-record').textContent = newest.id + ' · ' + newest.label + ' · 保存时间 ' + newest.completed_at_utc;
      $('input-peak').textContent = peak(newest.input.peak) + (newest.input.complete ? '' : '（汇总不完整）');
      $('dsp-peak').textContent = peak(newest.dsp.grip_peak);
      $('output-peak').textContent = peak(newest.output.grip_peak);
      $('trigger-peak').textContent = peak(newest.output.trigger_peak);
      $('run-stop').textContent = (newest.stop_reason || '未知') + (newest.error ? ' · ' + newest.error : '');
      $('run-reports').textContent = '写入 ' + (newest.output.reports ?? '未知') + ' 包 / 非中性 ' + (newest.output.nonzero_reports ?? '未知') + ' 包；不等同于主观震感';
      $('run-cleanup').textContent = (Array.isArray(newest.cleanup_errors) ? newest.cleanup_errors.length ? newest.cleanup_errors.join('；') : '未记录清理错误' : '清理数据未知') +
        ' / RAM ' + (newest.ram_unchanged === true ? '一致' : newest.ram_unchanged === false ? '不一致' : '未验证');
      const queue = newest.queue_anomalies;
      $('run-timing').textContent = '丢弃 ' + (queue.dropped ?? '未知') + ' / 过期 ' + (queue.expired ?? '未知') + ' / 欠载 ' + (queue.underruns ?? '未知') +
        '；单次 HID 写最大 ' + (newest.hid_write.max_us ?? '未知') + ' μs（主机时间）；峰值处理 ' +
        (newest.peak_shaping === 'soft' ? '柔和限幅' : '原有硬限幅');
      $('diagnostic-notes').replaceChildren();
      for (const note of newest.notes) {
        const item = document.createElement('li'); item.textContent = note; $('diagnostic-notes').append(item);
      }
      for (const run of data.records) {
        const row = document.createElement('tr');
        for (const value of [run.id, (run.recorded_physical_output ? '物理报告' : '无物理报告') + ' / ' +
          (run.elapsed_ms === null ? '时长未知' : (run.elapsed_ms / 1000).toFixed(1) + ' s'), run.diagnosis.title, run.stop_reason || '未知']) {
          const cell = document.createElement('td'); cell.textContent = value; row.append(cell);
        }
        $('history-body').append(row);
      }
      $('run-totals').textContent = '仅最近 ' + data.totals.records + ' 条：含物理报告 ' + data.totals.physical_records +
        ' 条，异常 ' + data.totals.abnormal_records + ' 条，采集输入为零 ' + data.totals.zero_input_records + ' 条。并非单一会话或累计在线时长。';
    }
    const warnings = data.warnings.map(item => item.id + '：' + item.message);
    const sessions = data.sessions || {records:[], warnings:[]};
    $('session-body').replaceChildren();
    $('session-status').textContent = sessions.records.length ? '最近 ' + sessions.records.length + ' 个有会话 ID 的监督记录；不是长时稳定性验收结论。' :
      '尚无新版本监督会话记录。下次重新启动持续游玩命令后会开始记录；旧运行不能回填归属。';
    for (const session of sessions.records) {
      const summary = session.summary, row = document.createElement('tr');
      const statusText = summary.status === 'recording' ? '未记录退出（存活未验证）' :
        summary.status === 'stopped' ? '已记录退出' : '异常退出记录';
      for (const value of [session.id + ' / ' + (session.profile_name || '未命名'), statusText + ' / ' + (summary.exit_reason || '未知'),
        (summary.cycles_recorded ?? '未知') + ' / ' + (summary.cycles_started ?? '未知') + '，失败 ' + (summary.cycles_failed ?? '未知'),
        typeof summary.stream_loop_ms_sum === 'number' ? (summary.stream_loop_ms_sum / 1000).toFixed(1) + ' s' : '未知',
        typeof summary.max_stream_gap_ms === 'number' ? summary.max_stream_gap_ms.toFixed(1) + ' ms' : '未知']) {
        const cell = document.createElement('td'); cell.textContent = value; row.append(cell);
      }
      $('session-body').append(row);
    }
    for (const warning of sessions.warnings) warnings.push(warning.id + '：' + warning.message);
    if (current.playback.error) warnings.push(current.playback.error);
    if (current.device.error) warnings.push(current.device.error);
    if (data.without_result.length) warnings.push(data.without_result.length + ' 个目录没有结果，可能仍在运行或曾中断，不能据此判断进程存活。');
    $('diagnostics-status').textContent = '刷新于 ' + new Date().toLocaleTimeString() + ' · ' +
      (data.records.length ? '显示最近已保存记录。' : '尚无可读的运行记录。') + (warnings.length ? ' ' + warnings.join('；') : '');
  } catch (error) {
    $('diagnostics-status').textContent = '诊断刷新失败，已有显示可能过期：' + error.message;
  } finally {button.disabled = false;}
}

async function api(path, payload) {
  const response = await fetch(path, {method: payload ? 'POST' : 'GET',
    headers: {'X-Settings-Token': token, ...(payload ? {'Content-Type':'application/json'} : {})},
    ...(payload ? {body: JSON.stringify(payload)} : {})});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || '请求失败'); error.status = response.status; throw error;
  }
  return data;
}
function status(message, tone = '') {
  $('status').textContent = message; $('status').dataset.tone = tone;
}
function values() {
  return Object.fromEntries(fields.map(field => [field, booleans.has(field) ? $(field).checked :
    numerics.has(field) ? Number($(field).value) : $(field).value]));
}
function request() {
  const target = 'user/' + $('slug').value + '.json';
  return {base: selected.id, values: values(), slug: $('slug').value,
    expected_revision: target === selected.id ? selected.revision : null};
}
function update() {
  $('native_rumble_gain').disabled = $('native_rumble_mode').value !== 'overlay';
  $('native-warning').hidden = $('native_rumble_mode').value !== 'overlay';
  const gripOn = $('grip_output').checked;
  $('preset').disabled = !gripOn;
  $('gain').disabled = !gripOn;
  $('gain-range').disabled = !gripOn;
  $('trigger-fields').disabled = !$('trigger_output').checked;
  $('vad-warning').hidden = !$('voice_vad').checked;
  $('voice_filter_profile').disabled = !$('voice_vad').checked;
  const preview = {...selected.profile, ...values(), sample_cap:0.06,
    trigger_sample_cap:0.06, status:'custom settings; hardware sensation and stability not validated'};
  delete preview.validation_evidence;
  $('json-preview').textContent = JSON.stringify(preview, null, 2);
  $('dirty').textContent = dirty ? '有未保存的修改' : '已载入';
  $('save').textContent = selected.id === 'user/' + $('slug').value + '.json' ? '保存配置' : '另存为自定义配置';
  $('delete-profile').hidden = !selected.writable;
  $('base-info').closest('.profile-identity').querySelector('summary').textContent='配置名称与文件 · '+selected.profile.name+(dirty?' · 未保存':'');
  $('application').textContent = $('audio_source_mode').value === 'system' ?
    '全局混音 · ' + $('audio_node_name').value : $('playback_application_name').value;
  renderAudioMetadata();
  runtimeButtons();
}
function markDirty() {
  clearBaselinePreview('编辑已变化，保存后请重新检查设备。');
  dirty = true; $('saved-result').hidden = true;
  status('有未保存的修改。'); update();
}
function showCommands(record) {
  $('saved-result').hidden = !record.launch_command || !record.inspect_command;
  $('saved-result').closest('details').hidden=$('saved-result').hidden;
  $('saved-path').textContent = '已保存的配置：profiles/' + record.id;
  $('launch-command').textContent = record.launch_command || '';
  $('inspect-command').textContent = record.inspect_command || '';
  $('test-command').textContent = record.test_command || '';
  $('launch-duration').textContent = '每轮 30 秒，持续循环到 Ctrl+C；不会在 30 秒后结束整个游玩会话。可从任意目录粘贴运行，复制本身不会启动程序。';
  $('test-duration').textContent = '按已保存的测试时长运行 ' + record.profile.default_seconds + ' 秒后自动停止。';
}
function populateSelect(field, preferred) {
  const select = $(field); select.replaceChildren();
  for (const item of state.catalog[field]) {
    const option = document.createElement('option'); option.value = item.path;
    option.textContent = (presetNames[item.name] || item.name) + ' / ' + item.name +
      (item.reason ? '（' + item.reason + '）' : '');
    option.disabled = !item.available || !item.supported; select.append(option);
  }
  if (preferred && !Array.from(select.options).some(option => option.value === preferred)) {
    const option = document.createElement('option'); option.value = preferred;
    option.textContent = preferred + '（资源不可用）'; option.disabled = true; select.append(option);
  }
  select.value = preferred || state.catalog[field].find(item => item.available && item.supported)?.path || '';
}
function selectProfile(record) {
  if (busy) return;
  if (dirty && !confirm('当前修改尚未保存。放弃修改并切换配置？')) return;
  selected = record; dirty = false;
  clearBaselinePreview();
  $('native-virtual-confirm').checked = false;
  try { localStorage.setItem(selectedProfileKey, record.id); } catch (_) { /* Optional UI preference only. */ }
  const profile = record.profile;
  for (const field of ['preset','auto_gain','trigger_preset']) populateSelect(field, profile[field]);
  for (const field of fields.filter(field => !['preset','auto_gain','trigger_preset'].includes(field))) {
    if (booleans.has(field)) $(field).checked = profile[field] === undefined ? field === 'grip_output' : !!profile[field];
    else $(field).value = profile[field] ?? (field === 'trigger_gain' ? 0.5333 : field === 'trigger_mode' ? 'auto' :
      field === 'audio_source_mode' ? 'application' : field === 'audio_target_serial' ? 0 :
      field === 'native_rumble_mode' ? 'off' : field === 'native_rumble_gain' ? .5 :
      field === 'peak_shaping' ? 'hard' : field === 'voice_filter_profile' ? 'balanced' : '');
  }
  for (const field of ['gain', 'trigger_gain']) $(field + '-range').value = $(field).value;
  $('slug').value = record.writable ? record.id.split('/').pop().replace(/\.json$/, '') : 'custom-audio';
  $('base-info').textContent = (record.writable ? '自定义配置：' : '来源配置（只读）：') + 'profiles/' + record.id;
  $('baseline').textContent = profile.baseline; $('application').textContent = profile.playback_application_name;
  populateAudioSources();
  for (const button of $('profiles').children) button.setAttribute('aria-pressed', String(button.dataset.id === record.id));
  $('resource-warnings').replaceChildren();
  for (const field of ['preset', 'auto_gain', 'trigger_preset']) {
    const match = state.catalog[field].find(item => item.path === profile[field]);
    if (profile[field] && (!match || !match.available || !match.supported)) {
      const p = document.createElement('p'); p.className = 'notice';
      p.textContent = field + '：资源缺失或格式不支持，保存前请重新选择。';
      $('resource-warnings').append(p);
    }
  }
  showCommands(record);
  status('已载入。保存只写本地配置文件。'); update();
}
function drawProfiles() {
  $('profile-count').textContent = String(state.profiles.length);
  $('profiles').replaceChildren();
  for (const record of state.profiles) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'profile-button';
    button.dataset.id = record.id; button.setAttribute('aria-pressed', 'false');
    const name = document.createElement('span'); name.textContent = record.profile.name || record.id;
    const kind = document.createElement('small'); kind.textContent = record.writable ? '自定义配置' : '预置 · 保留原文件';
    button.append(name, kind); button.addEventListener('click', () => selectProfile(record));
    $('profiles').append(button);
  }
}
async function action(kind) {
  if (busy) return;
  const invalid=Array.from($('settings').elements).find(control=>control.willValidate&&!control.validity.valid);
  if(invalid){
    const panel=invalid.closest('[data-workspace-panel]');if(panel)setWorkspaceView(panel.dataset.workspacePanel);
    for(let node=invalid.parentElement;node&&node!==$('settings');node=node.parentElement)if(node.tagName==='DETAILS')node.open=true;
  }
  if(!$('settings').reportValidity())return;
  busy = true;
  for (const id of ['save','validate','export','delete-profile']) $(id).disabled = true;
  // Freeze the form so a pending save cannot mark subsequent edits as saved.
  const controls = Array.from($('settings').querySelectorAll('input,select'));
  const disabledBefore = controls.map(control => control.disabled);
  const payload = request();
  for (const control of controls) control.disabled = true;
  status(kind === 'save' ? '正在保存…' : '正在校验…');
  try {
    const result = await api(kind === 'save' ? '/api/save' : '/api/validate', payload);
    if (kind === 'save') {
      state = await api('/api/state'); dirty = false; busy = false;
      drawProfiles(); selectProfile(state.profiles.find(item => item.id === result.id));
      showCommands(result);
      status('已保存。未启动采集或输出。', 'success');
    } else if (kind === 'export') {
      const blob = new Blob([JSON.stringify(result.profile, null, 2) + '\n'], {type:'application/json'});
      const url = URL.createObjectURL(blob), a = document.createElement('a');
      a.href = url; a.download = ($('slug').value || 'custom-audio') + '.json'; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      status('已导出 JSON；本机配置文件未改动。', 'success');
    } else status(result.message, 'success');
  } catch (error) {status(error.message, 'error');}
  finally {
    busy = false;
    controls.forEach((control, i) => control.disabled = disabledBefore[i]);
    for (const id of ['save','validate','export','delete-profile']) $(id).disabled = false;
    update();
  }
}
async function deleteProfile() {
  if (busy || !selected?.writable) return;
  const record = selected;
  const message = '删除自定义配置“' + record.profile.name + '”？\nprofiles/' + record.id +
    '\n原文件会移入 profiles/user/.trash，可手动恢复。' +
    (dirty ? '\n当前未保存的修改也会放弃。' : '') +
    '\n删除不发送停止信号；新监督器会在下一轮前检查配置是否仍存在。需要立即停止请在运行终端按 Ctrl+C。';
  if (!confirm(message)) return;
  busy = true;
  const controls = Array.from($('settings').querySelectorAll('input,select,button'));
  const disabledBefore = controls.map(control => control.disabled);
  controls.forEach(control => control.disabled = true);
  status('正在删除…');
  try {
    const result = await api('/api/delete', {id: record.id, expected_revision: record.revision});
    dirty = false;
    $('saved-result').hidden = true;
    state = await api('/api/state');
    drawProfiles(); busy = false;
    const next = state.profiles.find(item => item.id === 'generic-audio-trigger-candidate.json') || state.profiles[0];
    if (next) selectProfile(next);
    else {
      selected = null; $('settings').hidden = true;
      try { localStorage.removeItem(selectedProfileKey); } catch (_) { /* Optional preference. */ }
    }
    status('已删除。原文件保存在 ' + result.recovery_path + '；需要立即停止输出仍请使用 Ctrl+C。', 'success');
  } catch (error) {status(error.message, 'error');}
  finally {
    busy = false;
    controls.forEach((control, index) => control.disabled = disabledBefore[index]);
    if (selected) update();
  }
}
async function reloadProfiles() {
  if (busy || runtimeBusy) return;
  if (dirty && !confirm('有未保存的修改，重新载入会放弃它们。继续？')) return;
  const id = selected?.id;
  busy = true; runtimeButtons();
  try {
    const fresh = await api('/api/state');
    if (!fresh.profiles?.length) throw new Error('没有可载入的配置文件');
    state = fresh; dirty = false; busy = false; drawProfiles();
    selectProfile(state.profiles.find(record => record.id === id) || rememberedProfile());
    $('rumble-off-confirm').checked = false;
    status('已重新载入配置和版本。未停止或启动任何会话。', 'success');
    await refreshAudioSources();
  } catch(error) { status('重新载入失败：' + error.message, 'error'); }
  finally { busy = false; runtimeButtons(); }
}
function jumpToControl(id) {
  if ($('settings').hidden) return;
  const control=$(id);
  const panel=control.closest('[data-workspace-panel]');
  if(panel)setWorkspaceView(panel.dataset.workspacePanel);
  for(let node=control.parentElement;node&&node!==$('settings');node=node.parentElement)if(node.tagName==='DETAILS')node.open=true;
  control.closest('section')?.scrollIntoView({block:'start'});
  control.focus({preventScroll:true});
}
function clearBaselinePreview(message = '尚未检查当前设备。') {
  baselinePreview = null;
  $('baseline-confirm').checked = false;
  $('baseline-diff').hidden = true;
  $('baseline-diff-body').replaceChildren();
  $('baseline-status').textContent = message;
}
function showBaselineDiff(result) {
  const body = $('baseline-diff-body'); body.replaceChildren();
  const names = {uuid:'UUID',device_type:'型号',features_raw:'功能位',firmware:'固件',connection_mode:'连接方式'};
  const add = (name,before,after,matches) => {
    const row=document.createElement('tr');
    for (const value of [name,before,after,matches?'一致':'不同']) {
      const cell=document.createElement('td');cell.textContent=typeof value==='string'?value:JSON.stringify(value);row.append(cell);
    }
    body.append(row);
  };
  for(const item of result.diff.identity)add(names[item.field]||item.field,item.before,item.after,item.matches);
  for(const item of result.diff.configuration)add(item.index===0?'活动槽位':'配置校验值 '+item.index,item.before,item.after,item.matches);
  for(const item of result.diff.ram)add('RAM '+item.id+' · 变化 '+item.changed_bytes+' 字节',item.before_sha256.slice(0,12),item.after_sha256.slice(0,12),item.matches);
  $('baseline-diff').hidden=false;
}
async function baselineAction(kind) {
  if (busy || runtimeBusy || !runtimeKnown || runtimeState?.active || !selected || dirty) return;
  const record=selected;
  if(kind==='update' && (!baselinePreview?.can_update || !$('baseline-confirm').checked))return;
  const payload={id:record.id,expected_revision:record.revision};
  if(kind==='update')Object.assign(payload,{preview_id:baselinePreview.preview_id,confirm:true});
  busy=true;runtimeButtons();
  const controls=Array.from($('settings').querySelectorAll('input,select,button'));
  const disabledBefore=controls.map(control=>control.disabled);
  controls.forEach(control=>control.disabled=true);
  $('baseline-status').textContent=kind==='check'?'正在只读检查两次设备状态…':'正在重新读取并核对确认结果…';
  try {
    const result=await api('/api/baseline/'+kind,payload);
    if(kind==='check'){
      baselinePreview=result;$('baseline-confirm').checked=false;showBaselineDiff(result);
      $('baseline-status').textContent=result.message+' 快照：'+result.snapshot;
    }else{
      state=await api('/api/state');dirty=false;busy=false;drawProfiles();
      selectProfile(state.profiles.find(item=>item.id===record.id));
      $('baseline-status').textContent=result.message;
      $('rumble-off-confirm').checked=false;
      status(result.message,'success');
    }
  }catch(error){clearBaselinePreview('检查/更新失败：'+error.message);}
  finally{
    busy=false;controls.forEach((control,i)=>control.disabled=disabledBefore[i]);update();
  }
}
for (const field of [...fields, 'slug']) $(field).addEventListener('input', markDirty);
$('refresh-audio-sources').addEventListener('click', refreshAudioSources);
$('reload-profiles').addEventListener('click', reloadProfiles);
$('jump-audio').addEventListener('click', () => jumpToControl('audio_source_mode'));
$('jump-quality').addEventListener('click', () => jumpToControl('peak_shaping'));
$('jump-baseline').addEventListener('click', () => jumpToControl('baseline-check'));
$('audio_source_mode').addEventListener('change', () => {
  $('audio_node_name').value = ''; $('audio_target_serial').value = 0;
  populateAudioSources(); markDirty();
});
$('audio-source-choice').addEventListener('change', () => {
  if (!$('audio-source-choice').value) return;
  const node = JSON.parse($('audio-source-choice').value);
  $('playback_application_name').value = node.app || $('playback_application_name').value || 'Moonlight';
  $('audio_node_name').value = node.node;
  $('audio_target_serial').value = $('audio_source_mode').value === 'system' ? 0 : node.serial;
  markDirty();
});
for (const field of ['gain', 'trigger_gain']) {
  $(field).addEventListener('input', () => $(field + '-range').value = $(field).value);
  $(field + '-range').addEventListener('input', () => {$(field).value = $(field + '-range').value; markDirty();});
}
$('settings').addEventListener('submit', event => {event.preventDefault(); action('save');});
$('validate').addEventListener('click', () => action('validate'));
$('export').addEventListener('click', () => action('export'));
$('delete-profile').addEventListener('click', deleteProfile);
$('refresh-diagnostics').addEventListener('click', refreshDiagnostics);
for (const [button, source, label] of [['copy-command', 'inspect-command', '检查命令'],
  ['copy-launch-command', 'launch-command', '持续游玩命令'],
  ['copy-test-command', 'test-command', '短时测试命令']]) {
  $(button).addEventListener('click', async () => {
    try {await navigator.clipboard.writeText($(source).textContent); status(label + '已复制。', 'success');}
    catch (_) {status('无法访问剪贴板，请选中对应命令手动复制。', 'error');}
  });
}
window.addEventListener('beforeunload', event => {if (dirty || runtimeState?.active) {event.preventDefault(); event.returnValue = '';}});
$('rumble-off-confirm').checked = false;
$('rumble-off-confirm').addEventListener('input',runtimeButtons);
$('native-virtual-confirm').addEventListener('input',runtimeButtons);
$('native_rumble_mode').addEventListener('change', () => {
  $('rumble-off-confirm').checked = false; $('native-virtual-confirm').checked = false; markDirty();
});
$('runtime-start').addEventListener('click',()=>runtimeAction('start'));
$('runtime-stop').addEventListener('click',()=>runtimeAction('stop'));
$('baseline-check').addEventListener('click',()=>baselineAction('check'));
$('baseline-update').addEventListener('click',()=>baselineAction('update'));
$('baseline-confirm').checked=false;
$('baseline-confirm').addEventListener('input',runtimeButtons);
async function init() {
  try {
    state = await api('/api/state');
    if (!state.profiles.length) throw new Error('没有可读取的配置文件。');
    drawProfiles();
    selectProfile(rememberedProfile());
    $('settings').hidden = false;
    $('service-info').textContent = '本机设置 · ' + location.host + ' · 打开页面不启动输出';
    await refreshAudioSources();
    if (state.errors.length) {
      $('connection-error').hidden = false;
      $('connection-error').textContent = '部分配置未能读取：' + state.errors.map(item => item.id + ' · ' + item.error).join('；');
    }
  } catch (error) {
    $('connection-error').hidden = false;
    $('connection-error').textContent = error.message + '。如已刷新页面，请从启动终端的完整链接重新打开。';
  }
}
mountWorkspace();
init();
refreshDiagnostics();
pollRuntime();
