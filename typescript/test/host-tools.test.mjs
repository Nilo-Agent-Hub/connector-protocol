import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { hostTools } from '../host-tools.mjs';

test('each capability returns the packaged schemas in order', () => {
  const catalog = JSON.parse(readFileSync(new URL('../../tools/catalog.json', import.meta.url)));
  for (const [capability, tools] of Object.entries(catalog)) {
    assert.equal(JSON.stringify(hostTools(capability)), JSON.stringify(tools));
  }
});

test('notify retains the legacy call and describes the optional extension', () => {
  const [tool] = hostTools('notify');
  assert.equal(tool.name, 'agent_hub_notify');
  const {required, properties: p, additionalProperties} = tool.inputSchema;
  assert.deepEqual(required, ['title']);
  assert.equal(additionalProperties, false);
  assert.equal(p.title.maxLength, 200);
  assert.equal(p.body.maxLength, 4000);
  assert.equal(p.linkTopic.type, 'boolean');
  assert.deepEqual(p.priority.enum, ['low', 'normal', 'high', 'urgent']);
  assert.deepEqual(p.category.enum, ['info', 'task_result', 'alert', 'action_required']);
  assert.deepEqual(p.state.enum, ['active', 'warning', 'critical', 'unknown', 'resolved']);
  assert.equal(p.summary.maxLength, 300);
  assert.equal(p.link.pattern, '^https://');
  assert.equal(p.link.maxLength, 2048);
  assert.equal(p.dedupeKey.maxLength, 128);
  assert.equal(p.dedupeKey.minLength, 1);
});
