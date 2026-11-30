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
