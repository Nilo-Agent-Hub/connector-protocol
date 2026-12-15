import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { loadContract } from './load-contract.mjs';

const protocol = await loadContract('connector-protocol');
const runtimeCore = await loadContract('runtime-core');
const runtime = await loadContract('runtime');

const vectors = JSON.parse(readFileSync(new URL('../../tests/vectors/ncp2-pointer-contract.json', import.meta.url), 'utf8'));

test('TypeScript contracts match shared NCP 2.0 minimal pointer vectors', () => {
  assert.equal(protocol.WORK_ERROR_SESSION_MISSING, vectors.sessionMissingError);
  assert.deepEqual([...protocol.NCP2_RETIRED_MIRROR_OPS], vectors.retiredMirrorOps);
  for (const op of vectors.retiredMirrorOps) {
    assert.equal(protocol.isNcp2RetiredMirrorOp(op), true, op);
  }
  for (const op of vectors.activeOps) {
    assert.equal(protocol.isNcp2RetiredMirrorOp(op), false, op);
  }
});

test('sessionRecovery validation and effective policy align across connector-protocol and runtime modules', () => {
  const before = structuredClone(vectors);
  for (const entry of vectors.validSessionRecovery) {
    assert.equal(protocol.sessionRecoveryError(entry.value), null, JSON.stringify(entry.value));
    assert.equal(protocol.effectiveSessionMissingPolicy(entry.value), entry.effectiveOnMissing, JSON.stringify(entry.value));
    assert.equal(runtimeCore.genericRuntimeCapabilityExtensionsError({ sessionRecovery: entry.value }), null, JSON.stringify(entry.value));
    assert.equal(runtime.runtimeCapabilityExtensionsError({ sessionRecovery: entry.value }), null, JSON.stringify(entry.value));
  }
  for (const bad of vectors.invalidSessionRecovery) {
    assert.equal(protocol.sessionRecoveryError(bad), 'sessionRecovery', JSON.stringify(bad));
    assert.throws(() => protocol.effectiveSessionMissingPolicy(bad), /Invalid sessionRecovery/);
    assert.equal(runtimeCore.genericRuntimeCapabilityExtensionsError({ sessionRecovery: bad }), 'sessionRecovery', JSON.stringify(bad));
    assert.equal(runtime.runtimeCapabilityExtensionsError({ sessionRecovery: bad }), 'sessionRecovery', JSON.stringify(bad));
  }
  assert.deepEqual(vectors, before);
});

test('manifests with and without sessionRecovery keep backward compatibility', () => {
  for (const manifest of vectors.validManifests) {
    if ('sessionRecovery' in manifest) {
      assert.equal(protocol.sessionRecoveryError(manifest.sessionRecovery), null, manifest.id);
    }
    assert.equal(protocol.hasCapability(manifest, 'channel.receive'), true, manifest.id);
  }
  for (const manifest of vectors.invalidManifests) {
    assert.equal(protocol.sessionRecoveryError(manifest.sessionRecovery), 'sessionRecovery', manifest.id);
  }
});
