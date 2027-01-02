import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { loadContract } from './load-contract.mjs';

const interactive = await loadContract('interactive-apps');

test('interactive-apps contract aligns with tools/catalog.json capabilities', () => {
  const catalog = JSON.parse(readFileSync(new URL('../../tools/catalog.json', import.meta.url), 'utf8'));
  const present = catalog['turn.artifacts'][0];
  const props = present.inputSchema.properties.files.items.properties;
  assert.deepEqual(props.capabilities.items.enum, [...interactive.INTERACTIVE_ALL_CAPABILITIES]);
  assert.equal(interactive.INTERACTIVE_BRIDGE_PROTOCOL, 'nilo.app/v1');
  assert.equal(interactive.INTERACTIVE_MCP_APPS_COMPAT, '2026-01-26');
});

test('inline placement and agent publication are distinct from guest capabilities', () => {
  const catalog = JSON.parse(readFileSync(new URL('../../tools/catalog.json', import.meta.url), 'utf8'));
  const opts = catalog['turn.artifacts'][0].inputSchema.properties.files.items.properties;
  assert.deepEqual(opts.presentation.enum, ['card', 'inline']);
  assert.deepEqual(opts.agentState.enum, ['none', 'publish']);
  assert.deepEqual(interactive.normalizeInteractiveOptions({}), { presentation: 'card', agentState: 'none' });
  assert.throws(() => interactive.normalizeInteractiveOptions({ presentation: 'stage' }));
  assert.throws(() => interactive.normalizeInteractiveOptions({ agentState: 'publish' }));
  const [tool] = catalog['interactive.state'];
  assert.equal(tool.name, 'agent_hub_app_state');
  assert.equal(tool.inputSchema.properties.conversationId, undefined);
  assert.ok(!interactive.INTERACTIVE_ALL_CAPABILITIES.includes('interactive.state'));
  const get = { action: 'get', artifactAttachmentId: 'aaaaaaaa-1111-4111-8111-111111111111' };
  const pub = { ...get, action: 'publish', operationId: 'op-1', expectedVersion: 1,
    expectedRevision: 0, content: { x: 'x'.repeat(65528) } };
  assert.deepEqual(interactive.validateAppStateArgs(get), get);
  assert.deepEqual(interactive.validateAppStateArgs(pub), pub);
  for (const extra of [{ action: 'get' }, { stateKey: 'app:x' }, { content: { x: 'x'.repeat(65529) } },
    { operationId: 'a b' }, { expectedRevision: -1 }, { content: [] }, { expectedVersion: 0 }]) {
    assert.throws(() => interactive.validateAppStateArgs({ ...pub, ...extra }));
  }
});
