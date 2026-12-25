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
  'dsp_content_mode', 'dsp_mix_policy', 'native_rumble_mode', 'native_rumble_gain', 'peak_shaping', 'voice_filter_profile',
  'pcm_rumble_fallback', 'pcm_grip_gain', 'pcm_grip_boost', 'pcm_rumble_trigger_multiplier', 'pcm_trigger', 'pcm_trigger_gain', 'pcm_trigger_mode', 'pcm_trigger_motor',
  'pcm_trigger_motor_release_ms', 'pcm_trigger_motor_pulse_ms',
  'dsp_rumble_trigger', 'dsp_rumble_trigger_multiplier', 'dsp_rumble_trigger_mode', 'dsp_rumble_trigger_motor', 'dsp_rumble_trigger_motor_release_ms', 'dsp_rumble_trigger_motor_pulse_ms'];
const booleans = new Set(['grip_output', 'trigger_output', 'pressure_linked', 'duty_guard', 'voice_vad', 'pcm_trigger', 'pcm_rumble_fallback', 'dsp_rumble_trigger']);
const numerics = new Set(['gain', 'trigger_gain', 'default_seconds', 'audio_target_serial', 'native_rumble_gain',
  'pcm_grip_gain', 'pcm_grip_boost', 'pcm_rumble_trigger_multiplier', 'pcm_trigger_gain', 'pcm_trigger_motor_release_ms', 'pcm_trigger_motor_pulse_ms', 'dsp_rumble_trigger_multiplier', 'dsp_rumble_trigger_motor_release_ms', 'dsp_rumble_trigger_motor_pulse_ms']);
const presetNames = {'hpss-balanced':'纯净颗粒 · 均衡', 'hpss-full-texture':'全频纹理',
  'hpss-rounded':'柔和圆润', 'hpss-sensitive':'灵敏', 'hpss-sharp':'锐利',
  'hpss-punch':'均衡冲击', 'hpss-vehicle':'载具', 'default':'标准', 'responsive':'灵敏', 'stable':'平稳'};
let state, selected, dirty = false, busy = false;
let runtimeState = null, runtimeKnown = false, runtimeBusy = false, runtimeSequence = 0;
let pcmSocketCache = '';
let baselinePreview = null;
let baselineExpiryTimer = null;
function baselineBlocked() {
  if (baselinePreview && baselinePreview.diff.matches) return false;
  const same = selected && runtimeState?.profile_id === selected.id && runtimeState.profile_revision === selected.revision;
  const code = runtimeState?.latest_cycle_result?.error_code;
  if (code) return !!same && ['device_slot_changed','device_identity_changed','motor_ram_mismatch','device_changed_during_admission'].includes(code);
  const error = runtimeState?.latest_cycle_result?.error || '';
  return !!(same &&
    (error.includes('Device state changed') || error.includes('active slot changed') || /RAM differs from baseline \(blocks 6(?:[,)]|$)/.test(error)));
}
function displayRuntimeError(error) {
  if (!error) return '';
  const ramMismatch = error.match(/RAM differs from baseline \(blocks ([^)]+)\)/);
  if (ramMismatch)
    return 'RAM ' + ramMismatch[1] + ' 与基线不同，已停止输出。请打开“设备与基线”，点击“检查设备”，核对差异后再决定是否更新基线。';
  if (error.includes('Device state changed') || error.includes('configuration state changed') || error.includes('RAM differs from baseline'))
    return '设备状态与基线不一致，已停止输出。请打开“设备与基线”，点击“检查设备”，核对差异后再决定是否更新基线。';
  return error;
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
  workbench.append(rail,editor);editor.append($('workspace-tabs'),form);rail.append(runtime);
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
  const common=document.createElement('div');common.className='card-grid common-settings';
  common.append($('card-audio'),$('card-quality'));panels.tune.append(common);
  const modeNav=document.createElement('nav');modeNav.className='workspace-tabs output-tabs';
  modeNav.setAttribute('aria-label','输出参数');
  const outputPanels={dsp:$('card-dsp'),pcm:$('card-pcm')};
  const chooseOutput=mode=>{
    if(!Object.hasOwn(outputPanels,mode))mode='dsp';
    for(const [key,panel] of Object.entries(outputPanels))panel.hidden=key!==mode;
    for(const button of modeNav.children)button.setAttribute('aria-pressed',String(button.dataset.output===mode));
    try{sessionStorage.setItem('flydigi-output-editor',mode);}catch(_){}
  };
  for(const [mode,label] of Object.entries({dsp:'DSP 参数',pcm:'PCM 参数'})){
    const button=document.createElement('button');button.type='button';button.textContent=label;
    button.dataset.output=mode;button.setAttribute('aria-controls','card-'+mode);
    button.addEventListener('click',()=>chooseOutput(mode));modeNav.append(button);
  }
  panels.tune.append(modeNav,...Object.values(outputPanels));
  const modeHint=document.createElement('p');modeHint.className='hint output-editor-hint';
  modeHint.textContent='参数分页仅切换编辑视图；游玩模式在启动区选择。';modeNav.after(modeHint);
  let outputMode='dsp';try{outputMode=sessionStorage.getItem('flydigi-output-editor')||'dsp';}catch(_){}
  chooseOutput(outputMode);
  move('auto_gain',panels.processing);move('voice_filter_profile',panels.processing);
  move('baseline-check',panels.device);move('resource-warnings',panels.device);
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
    $('audio-source-status').textContent = '已读取 ' + audioNodes.length + ' 个播放流（仅元数据）';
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
  $('pcm-persistent').disabled = active || runtimeBusy;
  $('dsp-native').disabled = active || runtimeBusy;
  $('runtime-start').textContent = $('pcm-persistent').checked ? '启动 PCM 游玩' : $('dsp-native').checked ? '启动 DSP＋原生震动' : '启动音频震动';
  $('runtime-start').disabled = !ready || overlay || baselineBlocked();
  $('runtime-stop').disabled = runtimeBusy || !active || !runtimeState?.can_stop || ['stopping','finishing'].includes(runtimeState.phase);
    $('runtime-start-hint').textContent = !runtimeKnown ? '运行状态未确认，暂不能启动。' : blocked ?
    '输出被其他实例占用或锁不可读，请在原处停止。' : active ? '请等本次会话停止并清理完成后再启动。' : dirty ?
    '请先保存修改，再启动。' : baselineBlocked() ? '请到“设备与基线”检查设备，核对差异后再决定是否更新。' :
    overlay ? '此旧配置使用已停用的虚拟手柄叠加；请保存配置，再使用 DSP 原生混合开关。' :
    ($('pcm-persistent').checked || $('dsp-native').checked) ? '启动后运行 Moonlight 命令。' : '使用当前已保存配置。';
  $('runtime-selection').textContent = selected ? selected.profile.name + (dirty ? '（未保存）' : '') : '请先选择配置';
  $('runtime-selection').title = $('runtime-selection').textContent;
  if (selected) $('delete-profile').disabled = busy || (active && runtimeState.profile_id === selected.id);
  $('reload-profiles').disabled = busy || runtimeBusy;
  const baselineReady = runtimeKnown && !active && !blocked && !runtimeState?.closing && !busy && !runtimeBusy && selected && !dirty;
  $('baseline-check').disabled = !baselineReady;
  $('baseline-update').disabled = !baselineReady || !baselinePreview?.can_update || !$('baseline-confirm').checked;
}
function renderRuntime(snapshot) {
  runtimeState = snapshot; runtimeKnown = true;
  $('runtime-signal-hint').textContent = signalDiagnosis(snapshot);
  $('runtime-signal-hint').hidden = !$('runtime-signal-hint').textContent;
  $('moonlight-open').disabled = runtimeBusy;
  const clients = snapshot.moonlight_clients || [];
  $('moonlight-open-status').textContent = clients.length ?
    (clients.some(client => client.current_session) ? '已发现连接当前会话的 VRR Moonlight。' : '已发现 VRR Moonlight；若要连接当前会话，请先退出旧客户端。') : '';
  if (clients.some(client => client.needs_restart)) $('moonlight-open-status').textContent = 'Moonlight 已更新，请完全退出当前客户端后重新打开，以加载新映射。';
  const labels = {recovering:'正在恢复输出',waiting_pcm:'等待触觉数据',idle:'未启动',starting:'启动中',running:'运行中',waiting_stream:'等待串流',
    waiting_device:'等待手柄',settling:'正在检查手柄',cycle_gap:'切换轮次',stopping:'停止中',
    finishing:'正在结束',stopped:'已停止',error:'运行异常',external_busy:'其他实例占用',unavailable:'输出锁不可读'};
  $('runtime-phase').textContent = labels[snapshot.phase] || snapshot.phase;
  $('runtime-badge').textContent = snapshot.active ? '持续会话 · ' + (labels[snapshot.phase] || snapshot.phase) : labels[snapshot.phase] || '未启动';
  $('runtime-profile').textContent = snapshot.profile_name ? snapshot.profile_name + ' · profiles/' + snapshot.profile_id +
    ' · 版本 ' + snapshot.profile_revision.slice(0,12) : '本界面尚未启动配置';
  const summary = snapshot.session;
  $('runtime-session').textContent = snapshot.session_id ? snapshot.session_id + ' · 记录 ' + (summary?.cycles_recorded ?? 0) +
    ' / 启动 ' + (summary?.cycles_started ?? 0) + ' 轮' : '—';
  if (snapshot.pcm_continuous) {
    const progress = snapshot.session_progress;
    $('runtime-session').textContent = snapshot.session_id + ' · 消费者启动 ' + (progress?.consumer_starts ?? summary?.cycles_started ?? '—') +
      ' 次 · 本次连接已保存 ' + (progress?.statistics_segments ?? '—') + ' 段统计（每 30 秒，结束时补存尾段）';
  }
  $('runtime-process').textContent = snapshot.phase === 'external_busy' ? '本页面不控制其他实例，请回原界面或终端停止。' :
    snapshot.active ? '本界面托管 PID ' + snapshot.pid + '；会话主机经过约 ' + Math.floor(snapshot.elapsed_seconds || 0) + ' 秒（含等待）' :
    snapshot.returncode !== undefined ? '退出码 ' + snapshot.returncode + ' · ' + (summary?.exit_reason || '结束原因未记录') : '没有本界面托管的进程';
  $('observer-toggle').disabled = !snapshot.active || snapshot.grip_source !== 'pcm' || runtimeBusy;
  $('observer-toggle').textContent = snapshot.observer_enabled ? '关闭观察' : '开启观察';
  if (snapshot.active && snapshot.grip_source === 'pcm') {
    const live = snapshot.pcm_live || {state:'unavailable'};
    const sourceText = pcmSourceText(live);
    $('observer-state').textContent = sourceText;
    $('observer-entry-status').textContent = typeof live.last_packet_age_ms === 'number' ? '距最后有效 PCM 包 ' + Math.round(live.last_packet_age_ms) + ' ms。' : '等待有效 PCM 数据。';
    const rejectLabels = {pcm_stale:'PCM 过期',pcm_future:'PCM 时间超前',pcm_protocol:'PCM 协议异常',pcm_player_mismatch:'玩家不匹配',pcm_sender_mismatch:'发送者不匹配',credential_mismatch:'进程凭据不匹配',pcm_payload_size:'PCM 内容长度异常',pcm_packet_size:'PCM 包长度异常',pcm_frame_count:'PCM 帧数异常',pcm_generation:'PCM 代次异常',pcm_foreign_uid:'非当前用户',short_header:'包头不完整',rumble_stale_or_future:'普通震动时间异常',rumble_replay:'普通震动重复'};
    const reasons = Object.entries(live.reject_reasons || {}).sort((a,b)=>b[1]-a[1]).slice(0,4);
    if (reasons.length) $('observer-entry-status').textContent += ' 丢弃原因：' + reasons.map(([key,count])=>(rejectLabels[key] || key)+' '+count).join('，') + '。';
    for (const [id,key] of [['observer-packets','accepted'],['observer-nonzero','nonzero_packets'],['observer-rumble','rumble_events'],['observer-output','nonzero_reports']]) $(id).textContent = live[key] ?? '—';
    $('runtime-process').textContent += '；' + sourceText +
      (typeof live.last_packet_age_ms === 'number' ? '，距最后有效 PCM 包 ' + Math.round(live.last_packet_age_ms) + ' ms' : '') +
      '；本次连接接收 ' + (live.accepted ?? '未知') + '、拒绝 ' + (live.rejected ?? '未知') + '、欠载 ' + (live.underruns ?? '未知') +
      '。状态约每秒更新，不代表实际震感。';
    $('runtime-process').textContent += ' 消费者：PCM 非零包 ' + (live.nonzero_packets ?? '未知') +
      '，普通震动事件 ' + (live.rumble_events ?? '未知') + '，普通震动补偿块 ' + (live.rumble_fallback_blocks ?? '未知') +
      '；手柄输出帧 ' + (live.reports_sent ?? '尚未开始') + '，其中非零 ' + (live.nonzero_reports ?? '尚未开始') + '（本次连接，仅表示发送完成）。';
    const observer = snapshot.pcm_observer;
    if (observer) {
      const remaining = observer.remaining_seconds;
      if (typeof remaining === 'number') {
        $('runtime-process').textContent += ' 转发器' + (observer.phase === 'waiting' ? '等待首包' : '观察') +
          '剩余 ' + Math.ceil(remaining) + ' 秒' + (observer.phase === 'observing' && remaining <= 60 ? '，即将到期，请准备结束会话。' : '。');
      }
      $('runtime-process').textContent += ' 转发器：有效接收 ' + (observer.received ?? '未知') +
        '，已送入消费者 socket ' + (observer.forwarded ?? '未知') + '，转发失败 ' + (observer.forward_dropped ?? '未知') +
        '（队列满 ' + (observer.forward_failures?.queue_full ?? 0) + '，消费者不可达 ' + (observer.forward_failures?.consumer_unavailable ?? 0) + '），拒绝 ' + (observer.rejected ?? '未知') +
        (typeof observer.last_valid_age_ms === 'number' ? '，距最后有效 PCM 包 ' + Math.round(observer.last_valid_age_ms) + ' ms' : '，尚无有效包') + '。';
    }
  }
  if (!snapshot.active || snapshot.grip_source !== 'pcm' || !snapshot.observer_enabled) {
    $('observer-state').textContent = '已关闭'; $('observer-entry-status').textContent = snapshot.active && snapshot.grip_source === 'pcm' ? '点击“开启观察”查看实时数据。' : '先启动 PCM 游玩，再开启观察。';
    for (const id of ['observer-packets','observer-nonzero','observer-rumble','observer-output']) $(id).textContent = '—';
  }
  const log = snapshot.log_tail || '暂无本界面运行日志。';
  if ($('runtime-log').textContent !== log) $('runtime-log').textContent = log;
  const observerReasons = {waiting_timeout:'转发器等待首包超时', duration_limit:'转发器已达到观察时限', interrupted:'转发器被中断'};
  if (snapshot.observer_stop_reason) $('runtime-process').textContent += '；' + (observerReasons[snapshot.observer_stop_reason] || snapshot.observer_stop_reason);
  const observerError = snapshot.observer_error_tail;
  const managerError = snapshot.owner_error || snapshot.launch_error || snapshot.manager_error;
  const deviceMessages = {device_slot_changed:'手柄活动槽位已改变，请检查设备与基线。',device_identity_changed:'手柄身份或连接方式已改变，请检查当前设备。',motor_ram_mismatch:'马达配置 RAM 与基线不一致，请检查设备与基线。',device_changed_during_admission:'检查期间设备身份或槽位改变，请确认设备连接后重新检查。'};
  const cycleError = deviceMessages[snapshot.latest_cycle_result?.error_code] || snapshot.latest_cycle_result?.error;
  $('runtime-error').hidden = !(managerError || cycleError || observerError);
  $('runtime-error').textContent = [...new Set([managerError, cycleError, observerError].filter(Boolean).map(displayRuntimeError))].join(' · ');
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
// The forward socket is chosen by the server when a recording is prepared; the page never builds it.
function pcmSocketPath() {
  return pcmSocketCache;
}
$('pcm-persistent').addEventListener('change', () => {
  $('pcm-order-hint').hidden = !$('pcm-persistent').checked;
  $('pcm-direct-panel').hidden = !$('pcm-persistent').checked;
  if ($('pcm-persistent').checked) directRefresh();
  runtimeButtons();
});
const LABELS = {lease: '输出锁', socket: '转发路径', controller: '手柄接口'};
async function directRefresh() {
  try {
    const s = await api('/api/direct/status');
    const lines = Object.entries(s.preflight.checks).map(([k, v]) => (v.ok ? '✓ ' : '✗ ') + LABELS[k] + '：' + v.detail);
    $('pcm-direct-preflight').textContent = '生命周期：' + s.lifecycle.phase + '。' + lines.join('；');
  } catch (error) {
    $('pcm-direct-preflight').textContent = '预检读取失败：' + error.message;
  }
}
async function runtimeAction(action) {
  if (runtimeBusy) return;
  if (action === 'start' && (!runtimeKnown || busy || dirty || !selected)) return;
  if (action === 'stop' && (!runtimeState?.active || !runtimeState.can_stop)) return;
  if (action === 'start' && selected.profile.native_rumble_mode === 'overlay') return;
  if (action === 'start' && baselineBlocked()) return;
  const pcm = $('pcm-persistent').checked;
  const native = $('dsp-native').checked;
  const payload = action === 'start' ? {id:selected.id,expected_revision:selected.revision,rumble_off:true,
    native_virtual_only:$('native-virtual-confirm').checked,
    ...((pcm || native) ? {grip_source:pcm?'pcm':'dsp', moonlight_rumble:native, pcm_confirmed:true, pcm_socket:pcmSocketPath()} : {})} : {session_id:runtimeState.session_id};
  runtimeBusy = true; ++runtimeSequence; runtimeButtons();
  $('runtime-phase').textContent = action === 'stop' ? '已请求停止 · 等待清理' : '正在提交启动请求';
  $('runtime-error').hidden = true;
  try {
    if (action === 'start' && (pcm || native)) {
      $('runtime-phase').textContent = '正在准备 PCM 连接…';
      const prepared = await api('/api/pcm-record/prepare', {mode:'continuous', seconds:30});
      pcmSocketCache = prepared.forward_socket || '';
      payload.pcm_socket = pcmSocketCache;
    }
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

function signalDiagnosis(snapshot) {
  if (!snapshot.active) {
    if (snapshot.phase === 'error') return '输出已停止，请查看下方错误和最近运行记录。';
    return '';
  }
  if (snapshot.phase === 'waiting_device') return '尚未识别到手柄：检查 USB／接收器连接和手柄电源。';
  if (snapshot.phase === 'settling') return '手柄已出现，正在等待就绪并核对身份。';
  if (snapshot.phase === 'recovering') return '上次输出已结束，正在按重试规则恢复。';
  if (snapshot.phase === 'waiting_stream') return '尚未找到所选程序的播放流，请开始播放声音。';
  if (['stopping','finishing'].includes(snapshot.phase)) return '正在停止并清理输出。';
  if (snapshot.grip_source !== 'pcm') return '';
  const live = snapshot.pcm_live;
  if (!live || live.state === 'unavailable') return '实时信号状态暂不可用，不能据此判断没有震动。';
  if (live.source === 'rumble') return '正在使用普通震动兼容；没有原生 PCM 不代表连接故障。';
  if (live.state === 'receiving_zero') return '已收到有效 PCM，但内容为零；当前触觉输入静音。';
  if (live.state === 'receiving_nonzero') return '已收到非零 PCM；接收正常，不代表马达已实际震动。';
  if (live.state === 'interrupted') return 'PCM 已暂时中断；检查串流是否仍连接，普通震动可按配置回退。';
  if ((live.rejected ?? 0) > 0 && live.accepted === 0) return '数据曾被校验拒绝，请在运行详情查看拒绝原因。';
  return '尚未收到有效触觉数据；请确认串流连接并触发游戏反馈。游戏可能仅支持普通震动。';
}

function pcmSourceText(live) {
  const labels = {waiting:'等待首个有效 PCM 包', receiving_zero:'收到有效零内容 PCM',
    receiving_nonzero:'收到非零 PCM', receiving:'收到有效 PCM',
    interrupted:'PCM 数据暂时中断', unavailable:'实时 PCM 状态不可用'};
  if (!live || live.state === 'unavailable') return labels.unavailable;
  if (live.source === 'rumble') return '普通震动回退';
  return labels[live.state] || labels.unavailable;
}

function stopReasonText(reason) {
  const labels = {
    signal:'已请求停止', signal_before_output:'输出开始前已停止', duration_limit:'本轮正常结束',
    pcm_wait_timeout:'尚未收到触觉数据', scheduler_late:'输出调度超时',
    pressure_input_lost:'扳机压力输入断开', native_proxy_lost:'原生输入代理断开',
    renderer_eof:'DSP 音频处理进程结束', trigger_renderer_eof:'DSP 扳机音频处理进程结束',
    audio_stalled:'DSP 握把音频中断', trigger_audio_stalled:'DSP 扳机音频中断',
    selected_playback_disappeared:'所选播放流已消失'
  };
  return labels[reason] || reason || '未记录';
}

function nativeMixSummary(stats) {
  if (!stats || stats.mode !== 'overlay') return '';
  const policies = {overlay:'音频和原生叠加', audio_first:'音频优先', native_first:'原生优先'};
  const count = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : '未知';
  const sides = ['左', '右'].map((name, side) => {
    const source = stats.source_blocks?.[side];
    if (!source) return name + '侧来源未记录';
    return name + '侧：音频 ' + count(source.audio) + '、原生 ' + count(source.native) +
      '、叠加 ' + count(source.mixed) + '、静音 ' + count(source.silent) +
      ' 块；混合限幅 ' + count(stats.clipped_samples?.[side]) + ' 样本';
  });
  return 'DSP 原生混合：' + (policies[stats.mix_policy] || '策略未记录') + '。' + sides.join('；') +
    '。混合阶段统计，不代表最终马达输出。';
}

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
      $('run-stop').title = newest.stop_reason || '';
      $('run-stop').textContent = stopReasonText(newest.stop_reason) + (newest.error ? ' · ' + newest.error : '');
      $('run-reports').textContent = '写入 ' + (newest.output.reports ?? '未知') + ' 包 / 非中性 ' + (newest.output.nonzero_reports ?? '未知') + ' 包；不等同于主观震感';
      $('run-cleanup').textContent = (Array.isArray(newest.cleanup_errors) ? newest.cleanup_errors.length ? newest.cleanup_errors.join('；') : '未记录清理错误' : '清理数据未知') +
        ' / RAM ' + (newest.ram_unchanged === true ? '一致' : newest.ram_unchanged === false ? '不一致' : '未验证');
      const queue = newest.queue_anomalies;
      $('run-timing').textContent = '丢弃 ' + (queue.dropped ?? '未知') + ' / 过期 ' + (queue.expired ?? '未知') + ' / 欠载 ' + (queue.underruns ?? '未知') +
        '；单次 HID 写最大 ' + (newest.hid_write.max_us ?? '未知') + ' μs（主机时间）；峰值处理 ' +
        (newest.peak_shaping === 'soft' ? '柔和限幅' : '原有硬限幅');
      const dsp = newest.dsp_stream;
      if (dsp && typeof dsp.grip_last_data_age_ms === 'number') {
        $('run-timing').textContent += '；DSP 结束时距握把数据 ' + Math.round(dsp.grip_last_data_age_ms) +
          ' ms，队列剩余 ' + (dsp.grip_pending_samples ?? '未知') + ' 样本' +
          (typeof dsp.trigger_last_data_age_ms === 'number' ? '；距扳机数据 ' + Math.round(dsp.trigger_last_data_age_ms) + ' ms' : '') + '。';
      }
      const pcm = newest.pcm_consumer;
      if (pcm && pcm.accepted !== null && pcm.accepted !== undefined) {
        const age = typeof pcm.age_at_close_ms === 'number' ? pcm.age_at_close_ms.toFixed(0) + ' ms' : '未知';
        const reasons = Object.entries(pcm.reject_reasons || {}).filter(([, value]) => typeof value === 'number' && value > 0)
          .map(([key, value]) => key + ' ' + value).join('、');
        $('run-timing').textContent += '；PCM 本次连接接收 ' + pcm.accepted + ' 包（非零 ' + (pcm.nonzero_packets ?? '未知') +
          '）、拒绝 ' + (pcm.rejected ?? '未知') + '、欠载 ' + (pcm.underruns ?? '未知') +
          '，关闭时距最后有效包 ' + age + (reasons ? '；拒绝原因：' + reasons : '') +
          '。这些是已结束连接的数据；有效零包不代表连接中断。';
      }
      $('native-mix-summary').textContent = nativeMixSummary(newest.native_rumble);
      $('native-mix-summary').hidden = !$('native-mix-summary').textContent;
      $('diagnostic-notes').replaceChildren();
      for (const note of newest.notes) {
        const item = document.createElement('li'); item.textContent = note; $('diagnostic-notes').append(item);
      }
      for (const run of data.records) {
        const row = document.createElement('tr');
        for (const value of [run.id, (run.recorded_physical_output ? '物理报告' : '无物理报告') + ' / ' +
          (run.elapsed_ms === null ? '时长未知' : (run.elapsed_ms / 1000).toFixed(1) + ' s'), run.diagnosis.title, stopReasonText(run.stop_reason)]) {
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
        (typeof summary.max_stream_gap_ms === 'number' ? summary.max_stream_gap_ms.toFixed(1) + ' ms' : '未知') +
          (typeof summary.pcm_boundary_discarded_datagrams === 'number' ? '；PCM 轮前主动丢弃 ' + summary.pcm_boundary_discarded_datagrams + ' 包，清空上限命中 ' + summary.pcm_boundary_drain_limit_hits + ' 次' : '')]) {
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
  $('native_rumble_gain').disabled = false;
  const gripOn = $('grip_output').checked;
  $('preset').disabled = !gripOn;
  $('gain').disabled = !gripOn;
  $('gain-range').disabled = !gripOn;
  $('trigger-fields').disabled = !$('trigger_output').checked;
  // PCM trigger needs pressure linking (start_moonlight refuses it otherwise); it does not depend on the DSP trigger switch.
  // start_moonlight refuses pcm_trigger without pressure_linked, so never leave it checked while disabled.
  if (!$('pressure_linked').checked) $('pcm_trigger').checked = false;
  $('pcm_trigger').disabled = !$('pressure_linked').checked;
  const pcmOn = $('pcm_trigger').checked && $('pressure_linked').checked;
  $('pcm_trigger_gain').disabled = !pcmOn;
  // DSP native-rumble transfer uses this setting independently of PCM fallback.
  $('pcm_rumble_trigger_multiplier').disabled = !pcmOn;
  if (!$('pressure_linked').checked) $('dsp_rumble_trigger').checked = false;
  $('dsp_rumble_trigger').disabled = !$('pressure_linked').checked;
  const dspOn = $('dsp_rumble_trigger').checked && $('pressure_linked').checked;
  $('dsp_rumble_trigger_multiplier').disabled = !dspOn;
  const dspMotor = $('dsp_rumble_trigger_motor').value;
  $('dsp_rumble_trigger_motor').disabled = !dspOn;
  if (dspMotor !== 'off') $('dsp_rumble_trigger_mode').value = 'linear';
  $('dsp_rumble_trigger_mode').disabled = !dspOn || dspMotor !== 'off';
  $('dsp_rumble_trigger_motor_release_ms').disabled = !dspOn || dspMotor !== 'hold';
  $('dsp_rumble_trigger_motor_pulse_ms').disabled = !dspOn || dspMotor !== 'pulse';
  const motor = $('pcm_trigger_motor').value;
  $('pcm_trigger_motor').disabled = !pcmOn;
  // Motor and auto mode are mutually exclusive: while a motor is selected, the mode is pinned to linear.
  if (motor !== 'off') $('pcm_trigger_mode').value = 'linear';
  $('pcm_trigger_mode').disabled = !pcmOn || motor !== 'off';
  $('pcm_trigger_motor_release_ms').disabled = !pcmOn || motor !== 'hold';
  $('pcm_trigger_motor_pulse_ms').disabled = !pcmOn || motor !== 'pulse';
  $('vad-warning').hidden = !$('voice_vad').checked;
  $('voice_filter_profile').disabled = !$('voice_vad').checked;
  const cap = state?.policy?.sample_cap;       // single source: tools/safety_limits.py via /api/state
  const preview = {...selected.profile, ...values(), sample_cap:cap,
    trigger_sample_cap:cap, status:'custom settings; hardware sensation and stability not validated'};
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
function applyPcmParameterSchema(schema) {
  for (const key of ['pcm_grip_gain','pcm_grip_boost','pcm_trigger_gain','pcm_rumble_trigger_multiplier','dsp_rumble_trigger_multiplier']) {
    const spec = schema?.[key];
    if (!spec || ![spec.default,spec.ui_minimum,spec.maximum,spec.step].every(Number.isFinite) ||
        spec.ui_minimum > spec.maximum || spec.step <= 0) continue;
    for (const id of [key, key+'-range']) {
      const input = $(id);
      if (!input) continue;
      input.min = String(spec.ui_minimum); input.max = String(spec.maximum); input.step = String(spec.step);
    }
  }
}
function selectProfile(record) {
  if (busy) return;
  if (dirty && !confirm('当前修改尚未保存。放弃修改并切换配置？')) return;
  selected = record; dirty = false;
  clearBaselinePreview();
  $('native-virtual-confirm').checked = false;
  try { localStorage.setItem(selectedProfileKey, record.id); } catch (_) { /* Optional UI preference only. */ }
  const profile = {...record.profile, native_rumble_mode: 'off'};
  // Materialize legacy shared values on save, then let the two modes diverge.
  for (const [dsp, pcm] of Object.entries({dsp_rumble_trigger:'pcm_trigger',
    dsp_rumble_trigger_multiplier:'pcm_rumble_trigger_multiplier', dsp_rumble_trigger_mode:'pcm_trigger_mode',
    dsp_rumble_trigger_motor:'pcm_trigger_motor', dsp_rumble_trigger_motor_release_ms:'pcm_trigger_motor_release_ms',
    dsp_rumble_trigger_motor_pulse_ms:'pcm_trigger_motor_pulse_ms'})) {
    if (profile[dsp] === undefined) profile[dsp] = profile[pcm];
  }
  applyPcmParameterSchema(state.pcm_parameters);
  for (const field of ['preset','auto_gain','trigger_preset']) populateSelect(field, profile[field]);
  for (const field of fields.filter(field => !['preset','auto_gain','trigger_preset'].includes(field))) {
    if (booleans.has(field)) $(field).checked = profile[field] === undefined ? (field === 'grip_output' || field === 'pcm_rumble_fallback') : !!profile[field];
    else $(field).value = profile[field] ?? state.pcm_parameters?.[field]?.default ?? (field === 'trigger_gain' ? 0.5333 : field === 'trigger_mode' ? 'auto' :
      field === 'audio_source_mode' ? 'application' : field === 'audio_target_serial' ? 0 :
      field === 'dsp_content_mode' ? 'game' : field === 'dsp_mix_policy' ? 'overlay' : field === 'native_rumble_mode' ? 'off' : field === 'native_rumble_gain' ? .5 :
      field === 'peak_shaping' ? 'hard' : field === 'voice_filter_profile' ? 'balanced' :
      field === 'pcm_grip_gain' ? 0.3 : field === 'pcm_grip_boost' || field === 'pcm_rumble_trigger_multiplier' ? 1 : field === 'pcm_trigger_gain' ? 0.3 : field === 'pcm_trigger_mode' || field === 'dsp_rumble_trigger_mode' ? 'linear' :
      field === 'pcm_trigger_motor' || field === 'dsp_rumble_trigger_motor' ? 'off' : field === 'pcm_trigger_motor_release_ms' || field === 'dsp_rumble_trigger_motor_release_ms' ? 150 :
      field === 'pcm_trigger_motor_pulse_ms' || field === 'dsp_rumble_trigger_motor_pulse_ms' ? 150 : '');
  }
  for (const field of ['gain', 'trigger_gain', 'pcm_grip_gain', 'pcm_trigger_gain']) $(field + '-range').value = $(field).value;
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
    button.title = (record.profile.name || record.id) + ' · ' + kind.textContent;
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
    
    status('已重新载入配置和版本。未停止或启动任何会话。', 'success');
    await refreshAudioSources();
  } catch(error) { status('重新载入失败：' + error.message, 'error'); }
  finally { busy = false; runtimeButtons(); }
}
function clearBaselinePreview(message = '尚未检查当前设备。') {
  baselinePreview = null;
  clearTimeout(baselineExpiryTimer);
  $('baseline-adopt').hidden = true;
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
      $('baseline-status').textContent = result.diff.matches ? '设备与基线一致，可开始游玩。' :
        result.can_update ? '检测到变化，请核对差异；确认当前设备配置正确后，可更新基线。' : '设备或连接方式不匹配，请使用对应的配置与基线。';
      $('baseline-adopt').hidden = !result.can_update;
      clearTimeout(baselineExpiryTimer);
      baselineExpiryTimer = setTimeout(() => {
        if (baselinePreview === result) {
          clearBaselinePreview('检查结果已过期，请重新检查设备。');
          runtimeButtons();
        }
      }, 120000);
    }else{
      state=await api('/api/state');dirty=false;busy=false;drawProfiles();
      selectProfile(state.profiles.find(item=>item.id===record.id));
      $('baseline-status').textContent=result.message;
      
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
for (const field of ['gain', 'trigger_gain', 'pcm_grip_gain', 'pcm_trigger_gain']) {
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

$('native-virtual-confirm').addEventListener('input',runtimeButtons);
$('native_rumble_mode').addEventListener('change', () => {
  $('native-virtual-confirm').checked = false; markDirty();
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
    $('service-info').textContent = location.host + ' · 打开页面不启动输出';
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

$('dsp-native').addEventListener('change',()=>{if ($('dsp-native').checked) $('pcm-persistent').checked=false;runtimeButtons();});
$('pcm-persistent').addEventListener('change',()=>{if ($('pcm-persistent').checked) $('dsp-native').checked=false;runtimeButtons();});
$('observer-open').addEventListener('click',()=>{
  setWorkspaceView('diagnostics');
  $('observer-panel').scrollIntoView({block:'nearest', behavior:'smooth'});
});
$('observer-toggle').addEventListener('click',async()=>{
  $('observer-toggle').disabled=true;
  try { renderRuntime(await api('/api/runtime/observer',{session_id:runtimeState?.session_id,enabled:!runtimeState?.observer_enabled})); }
  catch(error) { $('observer-entry-status').textContent='操作失败：'+error.message; }
  finally { await refreshRuntime(); }
});

$('moonlight-open').addEventListener('click',async()=>{
  $('moonlight-open').disabled=true;
  try {
    const result=await api('/api/runtime/moonlight',{session_id:runtimeState?.session_id, feedback_required:$('pcm-persistent').checked || $('dsp-native').checked});
    $('moonlight-open-status').textContent=result.message;
  } catch(error) { $('moonlight-open-status').textContent='启动失败：'+error.message; }
  finally { $('moonlight-open').disabled=false; }
});
