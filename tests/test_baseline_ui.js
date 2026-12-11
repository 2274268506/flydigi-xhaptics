// SPDX-License-Identifier: GPL-3.0-or-later
// Execute only the pure restart-gate function, without a browser or runtime API.
'use strict';
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../ui/app.js'), 'utf8');
const start = source.indexOf('function baselineBlocked() {');
const end = source.indexOf('\n}', start) + 2;
assert.ok(start >= 0 && end > start);
const context = {baselinePreview:null, selected:{id:'user/test.json',revision:'old'},
  runtimeState:{profile_id:'user/test.json',profile_revision:'old',
    latest_cycle_result:{error:'Device state changed (configuration state); output refused'}}};
vm.createContext(context);
vm.runInContext(source.slice(start,end),context);
assert.equal(context.baselineBlocked(),true);
context.selected.revision='updated';
assert.equal(context.baselineBlocked(),false);
context.baselinePreview={diff:{matches:false}};
context.selected.revision='old';
context.runtimeState.latest_cycle_result.error='RAM differs from baseline (blocks 5)';
assert.equal(context.baselineBlocked(),false);
context.runtimeState.latest_cycle_result.error='RAM differs from baseline (blocks 6)';
assert.equal(context.baselineBlocked(),true);
context.baselinePreview={diff:{matches:true}};
context.selected.revision='old';
assert.equal(context.baselineBlocked(),false);
context.baselinePreview=null;
context.runtimeState.latest_cycle_result.error='audio_stalled';
assert.equal(context.baselineBlocked(),false);
console.log('baseline UI gate regression passed; no API or device access');
context.runtimeState.latest_cycle_result={error_code:'device_slot_changed',error:'arbitrary translated message'};
assert.equal(context.baselineBlocked(),true);
context.selected.revision='new-version';
assert.equal(context.baselineBlocked(),false);
context.selected.revision='old';
context.runtimeState.latest_cycle_result.error_code='unknown_error';
assert.equal(context.baselineBlocked(),false);
