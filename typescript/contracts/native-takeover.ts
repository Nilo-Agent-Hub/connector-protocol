// SPDX-License-Identifier: MIT
/**
 * Shared coding registration and durable native-binding takeover contracts.
 * Defines the two-step offer/request handshake, response validation, durable
 * state evolution across standby/disconnect/reconnect, and atomic binding
 * conversion on first reference dispatch.
 */

/** Wire error code returned when a reference-dispatched native session is confirmed absent. */
export const ERROR_SESSION_MISSING = 'session_missing' as const;

export const NATIVE_BINDING_STATUSES = ['active', 'stale', 'revoked'] as const;
export type NativeBindingStatus = typeof NATIVE_BINDING_STATUSES[number];

/** Optional reference-dispatch and takeover flags on coding registration requests. */
export interface CodingRegistrationRequest {
  dispatchByRef?: boolean;
  resumeByRef?: boolean;
  takeOverNativeBindings?: boolean;
}

/** Gateway offers and acknowledgements returned from coding registration. */
export interface CodingRegistrationResponse {
  offersDispatchByRef?: boolean;
  offersNativeBindingTakeover?: boolean;
  dispatchByRef?: boolean;
  takeOverNativeBindings?: boolean;
}

/** Gateway capability flags for reference dispatch and native-binding takeover. */
export interface GatewayTakeoverCapabilities {
  supportsDispatchByRef: boolean;
  supportsNativeBindingTakeover: boolean;
}

/** Coding host capability and takeover requirement configuration. */
export interface HostTakeoverOptions {
  wantsDispatchByRef: boolean;
  supportsResumeByRef: boolean;
  requiresTakeover: boolean;
}

/** Durable takeover state paired with live per-instance reference-dispatch state. */
export interface NativeTakeoverState {
  durableTakeover: boolean;
  referenceDispatchActive: boolean;
  resumeByRef: boolean;
  ordinaryOutput: boolean;
  offersDispatchByRef: boolean;
  offersNativeBindingTakeover: boolean;
}

/** Gateway arbitration response and updated takeover state. */
export interface GatewayNegotiationResult {
  response: CodingRegistrationResponse;
  state: NativeTakeoverState;
}

/** Host two-step handshake follow-up registration decision. */
export interface HostTakeoverDecision {
  shouldSend: boolean;
  request: CodingRegistrationRequest;
}

/** Minimal protocol-relevant state of a bound native session. */
export interface NativeBinding {
  bindingId: string;
  topicId: string;
  sessionRef: string;
  status: NativeBindingStatus;
  historyCount: number;
}

/** Resolved delivery parameters for a topic with an existing native binding. */
export interface TakeoverDeliveryPlan {
  useReferenceDispatch: boolean;
  sessionRef: string;
  newSession: boolean;
  markedStale: boolean;
}

/** Resolved delivery plan paired with the updated binding state. */
export interface TakeoverDeliveryResult {
  delivery: TakeoverDeliveryPlan;
  binding: NativeBinding;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function assertAllowedKeys(value: unknown, allowed: readonly string[], label: string): Record<string, unknown> {
  if (!isPlainObject(value)) {
    throw new Error(`${label} must be an object`);
  }
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) {
      throw new Error(`unknown ${label} field: ${key}`);
    }
  }
  return value;
}

function requireBoolean(value: unknown, field: string): boolean {
  if (typeof value !== 'boolean') {
    throw new Error(`${field} must be a boolean`);
  }
  return value;
}

function optionalBoolean(obj: Record<string, unknown>, field: string): boolean | undefined {
  if (!(field in obj) || obj[field] === undefined) {
    return undefined;
  }
  return requireBoolean(obj[field], field);
}

function defaultBoolean(obj: Record<string, unknown>, field: string): boolean {
  if (!(field in obj) || obj[field] === undefined) {
    return false;
  }
  return requireBoolean(obj[field], field);
}

export function createInitialTakeoverState(): NativeTakeoverState {
  return {
    durableTakeover: false,
    referenceDispatchActive: false,
    resumeByRef: false,
    ordinaryOutput: false,
    offersDispatchByRef: false,
    offersNativeBindingTakeover: false,
  };
}

export function newLegacyRegistrationRequest(): CodingRegistrationRequest {
  return {};
}

export function newReferenceDispatchRegistrationRequest(resumeByRef: boolean): CodingRegistrationRequest {
  return {
    dispatchByRef: true,
    resumeByRef: requireBoolean(resumeByRef, 'resumeByRef'),
  };
}

export function newTakeoverRegistrationRequest(): CodingRegistrationRequest {
  return {
    dispatchByRef: true,
    resumeByRef: true,
    takeOverNativeBindings: true,
  };
}

export function isLegacyRegistrationShape(req: CodingRegistrationRequest): boolean {
  return (
    req.dispatchByRef === undefined &&
    req.resumeByRef === undefined &&
    req.takeOverNativeBindings === undefined
  );
}

export function validateCodingRegistrationRequest(req: CodingRegistrationRequest): CodingRegistrationRequest {
  const obj = assertAllowedKeys(
    req,
    ['dispatchByRef', 'resumeByRef', 'takeOverNativeBindings'],
    'CodingRegistrationRequest',
  );
  const dispatchByRef = optionalBoolean(obj, 'dispatchByRef');
  const resumeByRef = optionalBoolean(obj, 'resumeByRef');
  const takeOverNativeBindings = optionalBoolean(obj, 'takeOverNativeBindings');

  const reqDispatch = dispatchByRef === true;
  const reqResume = resumeByRef === true;
  const reqTakeover = takeOverNativeBindings === true;

  if (reqTakeover && (!reqDispatch || !reqResume)) {
    throw new Error('takeOverNativeBindings:true requires both dispatchByRef:true and resumeByRef:true');
  }
  if (reqResume && !reqDispatch) {
    throw new Error('resumeByRef:true requires dispatchByRef:true');
  }

  const normalized: CodingRegistrationRequest = {};
  if (dispatchByRef !== undefined) normalized.dispatchByRef = dispatchByRef;
  if (resumeByRef !== undefined) normalized.resumeByRef = resumeByRef;
  if (takeOverNativeBindings !== undefined) normalized.takeOverNativeBindings = takeOverNativeBindings;
  return normalized;
}

export function validateCodingRegistrationResponse(resp: CodingRegistrationResponse): CodingRegistrationResponse {
  const obj = assertAllowedKeys(
    resp,
    ['offersDispatchByRef', 'offersNativeBindingTakeover', 'dispatchByRef', 'takeOverNativeBindings'],
    'CodingRegistrationResponse',
  );
  const offersDispatchByRef = defaultBoolean(obj, 'offersDispatchByRef');
  const offersNativeBindingTakeover = defaultBoolean(obj, 'offersNativeBindingTakeover');
  const dispatchByRef = defaultBoolean(obj, 'dispatchByRef');
  const takeOverNativeBindings = defaultBoolean(obj, 'takeOverNativeBindings');

  if (takeOverNativeBindings && !dispatchByRef) {
    throw new Error('invalid registration response: takeOverNativeBindings:true requires dispatchByRef:true');
  }

  const normalized: CodingRegistrationResponse = {};
  if (offersDispatchByRef) normalized.offersDispatchByRef = true;
  if (offersNativeBindingTakeover) normalized.offersNativeBindingTakeover = true;
  if (dispatchByRef) normalized.dispatchByRef = true;
  if (takeOverNativeBindings) normalized.takeOverNativeBindings = true;
  return normalized;
}

export function validateGatewayTakeoverCapabilities(
  caps: GatewayTakeoverCapabilities,
): GatewayTakeoverCapabilities {
  const obj = assertAllowedKeys(
    caps,
    ['supportsDispatchByRef', 'supportsNativeBindingTakeover'],
    'GatewayTakeoverCapabilities',
  );
  const supportsDispatchByRef = defaultBoolean(obj, 'supportsDispatchByRef');
  const supportsNativeBindingTakeover = defaultBoolean(obj, 'supportsNativeBindingTakeover');
  if (supportsNativeBindingTakeover && !supportsDispatchByRef) {
    throw new Error('gateway cannot support native binding takeover without dispatchByRef');
  }
  return { supportsDispatchByRef, supportsNativeBindingTakeover };
}

export function validateHostTakeoverOptions(opts: HostTakeoverOptions): HostTakeoverOptions {
  const obj = assertAllowedKeys(
    opts,
    ['wantsDispatchByRef', 'supportsResumeByRef', 'requiresTakeover'],
    'HostTakeoverOptions',
  );
  const wantsDispatchByRef = defaultBoolean(obj, 'wantsDispatchByRef');
  const supportsResumeByRef = defaultBoolean(obj, 'supportsResumeByRef');
  const requiresTakeover = defaultBoolean(obj, 'requiresTakeover');
  if (requiresTakeover && (!wantsDispatchByRef || !supportsResumeByRef)) {
    throw new Error('host requiring takeover must enable both dispatchByRef and resumeByRef');
  }
  if (supportsResumeByRef && !wantsDispatchByRef) {
    throw new Error('host cannot enable resumeByRef without dispatchByRef');
  }
  return { wantsDispatchByRef, supportsResumeByRef, requiresTakeover };
}

export function validateNativeTakeoverState(state: NativeTakeoverState): NativeTakeoverState {
  const obj = assertAllowedKeys(
    state,
    [
      'durableTakeover',
      'referenceDispatchActive',
      'resumeByRef',
      'ordinaryOutput',
      'offersDispatchByRef',
      'offersNativeBindingTakeover',
    ],
    'NativeTakeoverState',
  );
  return {
    durableTakeover: defaultBoolean(obj, 'durableTakeover'),
    referenceDispatchActive: defaultBoolean(obj, 'referenceDispatchActive'),
    resumeByRef: defaultBoolean(obj, 'resumeByRef'),
    ordinaryOutput: defaultBoolean(obj, 'ordinaryOutput'),
    offersDispatchByRef: defaultBoolean(obj, 'offersDispatchByRef'),
    offersNativeBindingTakeover: defaultBoolean(obj, 'offersNativeBindingTakeover'),
  };
}

export function validateNativeBinding(binding: NativeBinding): NativeBinding {
  const obj = assertAllowedKeys(
    binding,
    ['bindingId', 'topicId', 'sessionRef', 'status', 'historyCount'],
    'NativeBinding',
  );
  if (typeof obj.bindingId !== 'string' || obj.bindingId.trim().length === 0) {
    throw new Error('bindingId must be a non-empty string');
  }
  if (typeof obj.topicId !== 'string' || obj.topicId.trim().length === 0) {
    throw new Error('topicId must be a non-empty string');
  }
  if (typeof obj.sessionRef !== 'string') {
    throw new Error('sessionRef must be a string');
  }
  if (
    typeof obj.status !== 'string' ||
    !(NATIVE_BINDING_STATUSES as readonly string[]).includes(obj.status)
  ) {
    throw new Error(`unsupported native binding status: ${String(obj.status)}`);
  }
  if (
    typeof obj.historyCount !== 'number' ||
    !Number.isInteger(obj.historyCount) ||
    obj.historyCount < 0
  ) {
    throw new Error('historyCount must be a non-negative integer');
  }
  return {
    bindingId: obj.bindingId,
    topicId: obj.topicId,
    sessionRef: obj.sessionRef,
    status: obj.status as NativeBindingStatus,
    historyCount: obj.historyCount,
  };
}

/** Arbitrate a coding registration request on the gateway side. */
export function negotiateNativeBindingTakeover(
  caps: GatewayTakeoverCapabilities,
  prior: NativeTakeoverState,
  req: CodingRegistrationRequest,
): GatewayNegotiationResult {
  const validCaps = validateGatewayTakeoverCapabilities(caps);
  const validPrior = validateNativeTakeoverState(prior);
  const validReq = validateCodingRegistrationRequest(req);

  const offersDispatch = validCaps.supportsDispatchByRef;
  const offersTakeover = validCaps.supportsDispatchByRef && validCaps.supportsNativeBindingTakeover;

  const reqDispatch = validReq.dispatchByRef === true;
  const reqResume = validReq.resumeByRef === true;
  const reqTakeover = validReq.takeOverNativeBindings === true;

  const response: CodingRegistrationResponse = {};
  if (offersDispatch) response.offersDispatchByRef = true;
  if (offersTakeover) response.offersNativeBindingTakeover = true;

  let durableTakeover = validPrior.durableTakeover;
  let referenceDispatchActive = false;
  let resumeByRef = false;
  let ordinaryOutput = false;

  if (reqTakeover) {
    if (offersTakeover) {
      response.dispatchByRef = true;
      response.takeOverNativeBindings = true;
      durableTakeover = true;
      referenceDispatchActive = true;
      resumeByRef = true;
      ordinaryOutput = true;
    }
  } else if (reqDispatch) {
    if (offersDispatch) {
      response.dispatchByRef = true;
      referenceDispatchActive = true;
      resumeByRef = reqResume;
      ordinaryOutput = durableTakeover && referenceDispatchActive;
    }
  }

  return {
    response,
    state: {
      durableTakeover,
      referenceDispatchActive,
      resumeByRef,
      ordinaryOutput,
      offersDispatchByRef: offersDispatch,
      offersNativeBindingTakeover: offersTakeover,
    },
  };
}

/** Decide whether a host should send a second-step registration request. */
export function hostNextTakeoverRequest(
  opts: HostTakeoverOptions,
  state: NativeTakeoverState,
): HostTakeoverDecision {
  const validOpts = validateHostTakeoverOptions(opts);
  const validState = validateNativeTakeoverState(state);

  if (!validOpts.wantsDispatchByRef) {
    return { shouldSend: false, request: newLegacyRegistrationRequest() };
  }

  if (validOpts.requiresTakeover) {
    if (validState.referenceDispatchActive && validState.durableTakeover) {
      return { shouldSend: false, request: newLegacyRegistrationRequest() };
    }
    if (validState.durableTakeover) {
      if (!validState.offersDispatchByRef) {
        return { shouldSend: false, request: newLegacyRegistrationRequest() };
      }
      if (validState.offersNativeBindingTakeover) {
        return { shouldSend: true, request: newTakeoverRegistrationRequest() };
      }
      return { shouldSend: true, request: newReferenceDispatchRegistrationRequest(true) };
    }
    if (!(validState.offersDispatchByRef && validState.offersNativeBindingTakeover)) {
      return { shouldSend: false, request: newLegacyRegistrationRequest() };
    }
    return { shouldSend: true, request: newTakeoverRegistrationRequest() };
  }

  if (validState.referenceDispatchActive || !validState.offersDispatchByRef) {
    return { shouldSend: false, request: newLegacyRegistrationRequest() };
  }
  return {
    shouldSend: true,
    request: newReferenceDispatchRegistrationRequest(validOpts.supportsResumeByRef),
  };
}

/** Validate a gateway registration response and advance durable/live host state. */
export function hostApplyTakeoverResponse(
  opts: HostTakeoverOptions,
  state: NativeTakeoverState,
  req: CodingRegistrationRequest,
  resp: CodingRegistrationResponse,
): NativeTakeoverState {
  const validOpts = validateHostTakeoverOptions(opts);
  const validState = validateNativeTakeoverState(state);
  const validReq = validateCodingRegistrationRequest(req);
  const validResp = validateCodingRegistrationResponse(resp);

  const reqDispatch = validReq.dispatchByRef === true;
  const reqResume = validReq.resumeByRef === true;
  const reqTakeover = validReq.takeOverNativeBindings === true;

  const respOffersDispatch = validResp.offersDispatchByRef === true;
  const respOffersTakeover = validResp.offersNativeBindingTakeover === true;
  const respDispatch = validResp.dispatchByRef === true;
  const respTakeover = validResp.takeOverNativeBindings === true;

  if (respDispatch && !reqDispatch) {
    throw new Error('unsolicited dispatchByRef:true acknowledgement');
  }
  if (respTakeover && !reqTakeover && !(validOpts.requiresTakeover && validState.durableTakeover)) {
    throw new Error('unsolicited takeOverNativeBindings:true acknowledgement');
  }

  const durableTakeover = validState.durableTakeover || (respDispatch && respTakeover);
  return {
    durableTakeover,
    referenceDispatchActive: respDispatch,
    resumeByRef: respDispatch && reqResume,
    ordinaryOutput: durableTakeover && respDispatch,
    offersDispatchByRef: respOffersDispatch,
    offersNativeBindingTakeover: respOffersDispatch && respOffersTakeover,
  };
}

/** Clear live per-instance state on standby, disconnect, or replacement while preserving durable takeover. */
export function disconnectTakeoverInstance(state: NativeTakeoverState): NativeTakeoverState {
  const validState = validateNativeTakeoverState(state);
  return {
    durableTakeover: validState.durableTakeover,
    referenceDispatchActive: false,
    resumeByRef: false,
    ordinaryOutput: false,
    offersDispatchByRef: false,
    offersNativeBindingTakeover: false,
  };
}

/** Compute the delivery plan and updated binding state for a topic with an existing native binding. */
export function resolveTakeoverDelivery(
  state: NativeTakeoverState,
  binding: NativeBinding,
  startNewSession = false,
): TakeoverDeliveryResult {
  const validState = validateNativeTakeoverState(state);
  const validBinding = validateNativeBinding(binding);
  requireBoolean(startNewSession, 'startNewSession');

  if (!validState.referenceDispatchActive) {
    throw new Error('delivery requires a live negotiated reference-dispatch instance');
  }
  if (validBinding.status === 'revoked') {
    throw new Error('revoked native binding cannot be converted or dispatched');
  }
  if (!validState.durableTakeover) {
    return {
      delivery: {
        useReferenceDispatch: false,
        sessionRef: '',
        newSession: false,
        markedStale: false,
      },
      binding: { ...validBinding },
    };
  }

  if (startNewSession) {
    const markedStale = validBinding.status === 'active';
    return {
      delivery: {
        useReferenceDispatch: true,
        sessionRef: '',
        newSession: true,
        markedStale,
      },
      binding: { ...validBinding, status: 'stale' },
    };
  }

  if (validBinding.status === 'active') {
    if (!validState.resumeByRef) {
      throw new Error('converting active native binding requires resumeByRef:true');
    }
    if (validBinding.sessionRef.trim().length === 0) {
      throw new Error('eligible active native binding requires non-empty sessionRef');
    }
    return {
      delivery: {
        useReferenceDispatch: true,
        sessionRef: validBinding.sessionRef,
        newSession: false,
        markedStale: true,
      },
      binding: { ...validBinding, status: 'stale' },
    };
  }

  return {
    delivery: {
      useReferenceDispatch: true,
      sessionRef: validBinding.sessionRef,
      newSession: false,
      markedStale: false,
    },
    binding: { ...validBinding },
  };
}
