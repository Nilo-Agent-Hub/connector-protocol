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
