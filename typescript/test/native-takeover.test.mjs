// SPDX-License-Identifier: MIT
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  ERROR_SESSION_MISSING,
  createInitialTakeoverState,
  disconnectTakeoverInstance,
  hostApplyTakeoverResponse,
  hostNextTakeoverRequest,
  isLegacyRegistrationShape,
  negotiateNativeBindingTakeover,
  newLegacyRegistrationRequest,
  newReferenceDispatchRegistrationRequest,
  newTakeoverRegistrationRequest,
  resolveTakeoverDelivery,
  validateCodingRegistrationRequest,
  validateCodingRegistrationResponse,
} from '../contracts/native-takeover.ts';

const vectors = JSON.parse(
  readFileSync(new URL('../../tests/vectors/native-binding-takeover.json', import.meta.url), 'utf8'),
);

test('shared vector metadata and session_missing constant align', () => {
  assert.equal(vectors.schemaVersion, 1);
  assert.equal(vectors.specSection, 'Reference dispatch');
  assert.equal(vectors.errorCodes.sessionMissing, ERROR_SESSION_MISSING);
});

test('gateway negotiation executes all shared vectors without mutation', () => {
  const before = structuredClone(vectors);
  for (const tc of vectors.gatewayNegotiation) {
    if (tc.expectError) {
      assert.throws(
        () => negotiateNativeBindingTakeover(tc.capabilities, tc.priorState, tc.request),
        `expected error for ${tc.id}`,
      );
      continue;
    }
    const got = negotiateNativeBindingTakeover(tc.capabilities, tc.priorState, tc.request);
    assert.deepEqual(got.response, tc.expectedResponse, `response mismatch for ${tc.id}`);
    assert.deepEqual(got.state, tc.expectedState, `state mismatch for ${tc.id}`);
  }
  assert.deepEqual(vectors, before);
});

test('host handshake executes all shared vectors without mutation', () => {
  const before = structuredClone(vectors);
  for (const tc of vectors.hostHandshake) {
    let state = structuredClone(tc.initialState);
    for (let idx = 0; idx < tc.steps.length; idx += 1) {
      const step = tc.steps[idx];
      if (step.action === 'applyResponse') {
        if (step.expectError) {
          assert.throws(
            () => hostApplyTakeoverResponse(tc.host, state, step.request, step.response),
            `expected error for ${tc.id} step ${idx}`,
          );
          continue;
        }
        state = hostApplyTakeoverResponse(tc.host, state, step.request, step.response);
        assert.deepEqual(state, step.expectedState, `state mismatch for ${tc.id} step ${idx}`);
      } else if (step.action === 'nextRequest') {
        if (step.expectError) {
          assert.throws(
            () => hostNextTakeoverRequest(tc.host, state),
            `expected error for ${tc.id} step ${idx}`,
          );
          continue;
        }
        const decision = hostNextTakeoverRequest(tc.host, state);
        assert.equal(decision.shouldSend, step.expectedShouldSend, `shouldSend mismatch for ${tc.id} step ${idx}`);
        assert.deepEqual(decision.request, step.expectedRequest, `request mismatch for ${tc.id} step ${idx}`);
      } else if (step.action === 'disconnect') {
        state = disconnectTakeoverInstance(state);
        assert.deepEqual(state, step.expectedState, `disconnect state mismatch for ${tc.id} step ${idx}`);
      } else if (step.action === 'resolveDelivery') {
        const startNewSession = Boolean(step.startNewSession);
        if (step.expectError) {
          assert.throws(
            () => resolveTakeoverDelivery(state, step.binding, startNewSession),
            `expected error for ${tc.id} step ${idx}`,
          );
          continue;
        }
        const res = resolveTakeoverDelivery(state, step.binding, startNewSession);
        assert.deepEqual(res.delivery, step.expectedDelivery, `delivery mismatch for ${tc.id} step ${idx}`);
        assert.deepEqual(res.binding, step.expectedBinding, `binding mismatch for ${tc.id} step ${idx}`);
      } else {
        assert.fail(`unknown step action: ${step.action}`);
      }
    }
  }
  assert.deepEqual(vectors, before);
});

test('invalid host responses are rejected without mutating state', () => {
  const before = structuredClone(vectors);
  for (const tc of vectors.invalidHostResponses) {
    if (tc.expectError) {
      assert.throws(
        () => hostApplyTakeoverResponse(tc.host, tc.priorState, tc.request, tc.response),
        `expected error for ${tc.id}`,
      );
    } else {
      assert.doesNotThrow(() => hostApplyTakeoverResponse(tc.host, tc.priorState, tc.request, tc.response));
    }
  }
  assert.deepEqual(vectors, before);
});

test('delivery conversion executes all shared vectors without mutation', () => {
  const before = structuredClone(vectors);
  for (const tc of vectors.deliveryConversion) {
    if (tc.expectError) {
      assert.throws(
        () => resolveTakeoverDelivery(tc.state, tc.binding, tc.startNewSession),
        `expected error for ${tc.id}`,
      );
      continue;
    }
    const res = resolveTakeoverDelivery(tc.state, tc.binding, tc.startNewSession);
    assert.deepEqual(res.delivery, tc.expectedDelivery, `delivery mismatch for ${tc.id}`);
    assert.deepEqual(res.binding, tc.expectedBinding, `binding mismatch for ${tc.id}`);
  }
  assert.deepEqual(vectors, before);
});

test('wire JSON shapes and strict runtime type checks', () => {
  const legacy = newLegacyRegistrationRequest();
  assert.equal(isLegacyRegistrationShape(legacy), true);
  assert.equal(JSON.stringify(legacy), '{}');

  const refNoResume = newReferenceDispatchRegistrationRequest(false);
  assert.equal(JSON.stringify(refNoResume), '{"dispatchByRef":true,"resumeByRef":false}');

  const takeover = newTakeoverRegistrationRequest();
  assert.equal(
    JSON.stringify(takeover),
    '{"dispatchByRef":true,"resumeByRef":true,"takeOverNativeBindings":true}',
  );

  for (const badReq of [null, [], { dispatchByRef: null }, { dispatchByRef: 'true' }, { dispatchByRef: 1 }, { extra: true }]) {
    assert.throws(() => validateCodingRegistrationRequest(badReq));
  }
  for (const badResp of [
    null,
    [],
    { takeOverNativeBindings: true },
    { dispatchByRef: false, takeOverNativeBindings: true },
    { dispatchByRef: 1 },
    { extra: true },
  ]) {
    assert.throws(() => validateCodingRegistrationResponse(badResp));
  }

  const liveState = {
    ...createInitialTakeoverState(),
    durableTakeover: true,
    referenceDispatchActive: true,
    resumeByRef: true,
    ordinaryOutput: true,
  };
  for (const badBinding of [
    { bindingId: '', topicId: 't1', sessionRef: 's1', status: 'active', historyCount: 0 },
    { bindingId: 'b1', topicId: ' ', sessionRef: 's1', status: 'active', historyCount: 0 },
    { bindingId: 'b1', topicId: 't1', sessionRef: 's1', status: 'unknown', historyCount: 0 },
    { bindingId: 'b1', topicId: 't1', sessionRef: 's1', status: 'active', historyCount: -1 },
    { bindingId: 'b1', topicId: 't1', sessionRef: 's1', status: 'active', historyCount: 1.5 },
  ]) {
    assert.throws(() => resolveTakeoverDelivery(liveState, badBinding, false));
  }
});

test('end-to-end gateway and replacement host preserve durable takeover and converted session', () => {
  const caps = { supportsDispatchByRef: true, supportsNativeBindingTakeover: true };
  const opts = { wantsDispatchByRef: true, supportsResumeByRef: true, requiresTakeover: true };

  let gwState = createInitialTakeoverState();
  let hostState = createInitialTakeoverState();

  // Round 1
  const r1 = newLegacyRegistrationRequest();
  let gwRes = negotiateNativeBindingTakeover(caps, gwState, r1);
  gwState = gwRes.state;
  hostState = hostApplyTakeoverResponse(opts, hostState, r1, gwRes.response);

  // Round 2
  let decision = hostNextTakeoverRequest(opts, hostState);
  assert.equal(decision.shouldSend, true);
  gwRes = negotiateNativeBindingTakeover(caps, gwState, decision.request);
  gwState = gwRes.state;
  hostState = hostApplyTakeoverResponse(opts, hostState, decision.request, gwRes.response);
  assert.equal(gwState.durableTakeover, true);
  assert.equal(hostState.ordinaryOutput, true);

  // First dispatch converts eligible active binding atomically.
  let binding = {
    bindingId: 'bind-ts-1',
    topicId: 'topic-ts-1',
    sessionRef: 'native-ts-1',
    status: 'active',
    historyCount: 20,
  };
  let deliv = resolveTakeoverDelivery(gwState, binding, false);
  assert.equal(deliv.delivery.markedStale, true);
  assert.equal(deliv.binding.status, 'stale');
  assert.equal(deliv.binding.sessionRef, 'native-ts-1');
  assert.equal(deliv.binding.historyCount, 20);
  binding = deliv.binding;

  // Standby/disconnect + fresh replacement host instance.
  gwState = disconnectTakeoverInstance(gwState);
  let replacementHost = createInitialTakeoverState();

  gwRes = negotiateNativeBindingTakeover(caps, gwState, newLegacyRegistrationRequest());
  gwState = gwRes.state;
  assert.equal(gwState.durableTakeover, true);
  assert.equal(gwState.referenceDispatchActive, false);
  replacementHost = hostApplyTakeoverResponse(opts, replacementHost, newLegacyRegistrationRequest(), gwRes.response);

  decision = hostNextTakeoverRequest(opts, replacementHost);
  assert.equal(decision.shouldSend, true);
  gwRes = negotiateNativeBindingTakeover(caps, gwState, decision.request);
  gwState = gwRes.state;
  replacementHost = hostApplyTakeoverResponse(opts, replacementHost, decision.request, gwRes.response);
  assert.equal(replacementHost.ordinaryOutput, true);

  // Converted binding remains stale, keeps sessionRef & history, no re-migration.
  deliv = resolveTakeoverDelivery(gwState, binding, false);
  assert.equal(deliv.delivery.markedStale, false);
  assert.equal(deliv.delivery.sessionRef, 'native-ts-1');
  assert.equal(deliv.binding.status, 'stale');
  assert.equal(deliv.binding.historyCount, 20);
});
