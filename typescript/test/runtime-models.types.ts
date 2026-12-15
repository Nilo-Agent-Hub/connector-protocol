import type * as Core from '../contracts/runtime-core.js';
import type * as Legacy from '../contracts/runtime.js';
import type {
  ConnectorManifest,
  Ncp2HelloAgent,
  Ncp2WorkPointerData,
  Ncp2WorkReceiptPayload,
  Ncp2WorkSettlePayload,
  SessionRecoveryCapability,
} from '../contracts/connector-protocol.js';
import { WORK_ERROR_SESSION_MISSING } from '../contracts/connector-protocol.js';
import type { SessionFailure } from '../contracts/coding.js';
import { isCodexRuntimeVersion, runtimeCapabilityExtensionsError } from '../contracts/runtime.js';
import { assertRuntimeSelection } from '../contracts/runtime-selection.js';
import { report, selection, view } from '../examples/custom-runtime.js';

// Existing callers can consume a generic report/view through the compatibility facade.
const legacyReport: Legacy.RuntimeReport = report;
const legacyView: Legacy.RuntimeView = view;
const nativeCapabilities: Legacy.RuntimeCapabilities = {
  ...report.capabilities, nativeSettings: 'codex', claudeBypassPermissions: false, claudeBypassBlocked: 'root', sideConversation: 'claude-btw',
};
const nativeReport: Legacy.RuntimeReport = { ...legacyReport, capabilities: nativeCapabilities, claude: { settings: { permissionMode: 'plan' }, source: 'configuration', conversion: 'native' } };
assertRuntimeSelection(selection, nativeReport);
isCodexRuntimeVersion('1.2.3');
runtimeCapabilityExtensionsError(nativeCapabilities as unknown as Record<string, unknown>);
const nativeRequest: Legacy.RuntimeRequest['payload'] = { settings: { approvalPolicy: 'on-request' }, claudeSettings: { effort: 'high' } };
const nativeKind: Legacy.RuntimeRequestKind = 'update-claude-settings';

// New callers use scalar settings without importing native options or an adapter enum.
const genericPayload: Core.RuntimeRequest['payload'] = { settings: { 'custom.mode': 'fast', temperature: 0.5 } };
// @ts-expect-error Public reports cannot acquire a brand field.
const brandedReport: Core.RuntimeReport = { ...report, claudeInstanceId: 'legacy-id' };
// @ts-expect-error Public capabilities do not advertise native adapter contracts.
const brandedCapability: Core.RuntimeCapabilities = { ...report.capabilities, nativeSettings: 'codex' };
// @ts-expect-error Public request kinds do not include legacy native update commands.
const brandedRequest: Core.RuntimeRequestKind = 'update-codex';
// @ts-expect-error Generic settings remain scalars, not arbitrary configuration objects.
const nestedSetting: Core.RuntimeSelection = { settings: { config: { arbitrary: true } } };
// @ts-expect-error Existing native settings still enforce the approved enum.
const invalidNative: Legacy.RuntimeRequest['payload'] = { settings: { approvalPolicy: 'arbitrary' } };
// @ts-expect-error Existing native contracts remain closed.
const unknownNative: Legacy.RuntimeNativeSettings = 'org.example.independent-agent';

// NCP 2.0 minimal pointer contract & sessionRecovery types.
const resumableRecovery: SessionRecoveryCapability = { resumeByRef: true, onMissing: 'require_decision' };
const ephemeralRecovery: SessionRecoveryCapability = { resumeByRef: false, onMissing: 'new_session_with_notice' };
// @ts-expect-error resumeByRef=true forbids new_session_with_notice (no silent rebinding).
const invalidRecovery: SessionRecoveryCapability = { resumeByRef: true, onMissing: 'new_session_with_notice' };
const legacyManifest: ConnectorManifest = {
  schemaVersion: 1, id: 'org.example.legacy', name: 'Legacy', version: '1.0.0',
  protocol: { major: 1, minor: 4 }, capabilities: ['channel.receive', 'channel.send'],
};
const pointerManifest: ConnectorManifest = { ...legacyManifest, sessionRecovery: resumableRecovery };
const helloAgent: Ncp2HelloAgent = {
  agentId: '00000000-0000-4000-8000-000000000001',
  instanceId: '00000000-0000-4000-8000-000000000002',
  declaration: pointerManifest,
  ready: true,
  sessionRecovery: resumableRecovery,
};
const coreCapsWithRecovery: Core.RuntimeCapabilities = { ...report.capabilities, sessionRecovery: ephemeralRecovery };
const refOffer: Ncp2WorkPointerData = { sessionRef: 'opaque-native-ref' };
const freshOffer: Ncp2WorkPointerData = { newSession: true };
// @ts-expect-error sessionRef and newSession:true are mutually exclusive on an offer.
const conflictingOffer: Ncp2WorkPointerData = { sessionRef: 'opaque-native-ref', newSession: true };
const missingReceipt: Ncp2WorkReceiptPayload = {
  workId: 'w1', claimKey: 'c1', digest: 'sha256:abc', outcome: 'rejected', code: WORK_ERROR_SESSION_MISSING,
};
const missingSettle: Ncp2WorkSettlePayload = {
  workId: 'w1', claimKey: 'c1', outcome: 'failed', reason: WORK_ERROR_SESSION_MISSING, result: { sessionRef: 'opaque-native-ref' },
};
const missingFailure: SessionFailure = { reason: 'session_missing' };

void [
  legacyView, nativeRequest, nativeKind, genericPayload, brandedReport, brandedCapability,
  brandedRequest, nestedSetting, invalidNative, unknownNative, helloAgent, coreCapsWithRecovery,
  refOffer, freshOffer, conflictingOffer, invalidRecovery, missingReceipt, missingSettle, missingFailure,
];
