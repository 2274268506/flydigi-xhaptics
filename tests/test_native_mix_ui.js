'use strict';
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../ui/app.js'), 'utf8');
const start = source.indexOf('function nativeMixSummary(');
const end = source.indexOf('\nasync function refreshDiagnostics', start);
const context = {};
vm.createContext(context);
vm.runInContext(source.slice(start, end), context);
assert.equal(context.nativeMixSummary(undefined), '');
assert.equal(context.nativeMixSummary({mode:'fallback'}), '');
assert.match(context.nativeMixSummary({mode:'overlay'}), /来源未记录/);
const summary = context.nativeMixSummary({mode:'overlay',mix_policy:'audio_first',
 source_blocks:[{audio:1,native:2,mixed:3,silent:4},{audio:0,native:1,mixed:0,silent:0}],clipped_samples:[5,0]});
assert.match(summary, /音频优先/);
assert.match(summary, /混合限幅 5 样本/);
assert.match(summary, /不代表最终马达输出/);
console.log('Native mix diagnostics UI checks passed');

const reasonStart = source.indexOf('function stopReasonText(');
const reasonEnd = source.indexOf('function nativeMixSummary', reasonStart);
vm.runInContext(source.slice(reasonStart, reasonEnd), context);
assert.equal(context.stopReasonText('native_proxy_lost'), '原生输入代理断开');
assert.equal(context.stopReasonText('duration_limit'), '本轮正常结束');
assert.equal(context.stopReasonText('future_reason'), 'future_reason');
assert.equal(context.stopReasonText(null), '未记录');

const sourceStart = source.indexOf('function pcmSourceText(');
const sourceEnd = source.indexOf('function stopReasonText', sourceStart);
vm.runInContext(source.slice(sourceStart, sourceEnd), context);
assert.equal(context.pcmSourceText({state:'waiting',source:'rumble'}), '普通震动回退');
assert.equal(context.pcmSourceText({state:'interrupted',source:'rumble'}), '普通震动回退');
assert.equal(context.pcmSourceText({state:'unavailable',source:'rumble'}), '实时 PCM 状态不可用');
assert.equal(context.pcmSourceText({state:'receiving_zero',source:'pcm'}), '收到有效零内容 PCM');

const diagnosisStart = source.indexOf('function signalDiagnosis(');
const diagnosisEnd = source.indexOf('function pcmSourceText', diagnosisStart);
vm.runInContext(source.slice(diagnosisStart, diagnosisEnd), context);
const diagnose = live => context.signalDiagnosis({active:true,grip_source:'pcm',phase:'running',pcm_live:live});
assert.match(diagnose({state:'waiting',source:'rumble'}), /普通震动兼容/);
assert.match(diagnose({state:'receiving_zero',source:'pcm'}), /内容为零/);
assert.match(diagnose({state:'unavailable'}), /不能据此判断/);
assert.match(diagnose({state:'waiting',accepted:0,rejected:2}), /校验拒绝/);
assert.match(context.signalDiagnosis({active:true,phase:'waiting_device'}), /手柄/);
assert.equal(context.signalDiagnosis({active:false,phase:'stopped'}), '');
