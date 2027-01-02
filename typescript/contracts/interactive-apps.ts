// SPDX-License-Identifier: MIT
/**
 * Public runtime bridge contract for sandboxed interactive artifacts (`nilo.app/v1`).
 * Overlapping lifecycle, message, and tool methods align with MCP Apps
 * (`io.modelcontextprotocol/ui`, protocolVersion `2026-01-26`); Nilo-specific
 * conversation asset, state, and composer methods live under `nilo/*`.
 */
import type { InteractiveAssetRef, InteractiveCapability } from './protocol.js';

export const INTERACTIVE_BRIDGE_PROTOCOL = 'nilo.app/v1' as const;
export const INTERACTIVE_MCP_APPS_COMPAT = '2026-01-26' as const;

export const INTERACTIVE_DEFAULT_CAPABILITIES = [
  'assets.read',
  'state.store',
  'chat.compose',
] as const satisfies readonly InteractiveCapability[];

export const INTERACTIVE_EXPLICIT_CAPABILITIES = [
  'ui.message',
  'media.image.generate',
  'media.speech.generate',
  'space.items.read',
  'space.items.create',
] as const satisfies readonly InteractiveCapability[];

export const INTERACTIVE_ALL_CAPABILITIES = [
  ...INTERACTIVE_DEFAULT_CAPABILITIES,
  ...INTERACTIVE_EXPLICIT_CAPABILITIES,
] as const satisfies readonly InteractiveCapability[];

export type InteractiveBridgeErrorCode =
  | 'unauthorized_capability'
  | 'user_declined'
  | 'asset_not_found'
  | 'asset_too_large'
  | 'state_conflict'
  | 'state_too_large'
  | 'rate_limited'
  | 'offline'
  | 'capability_unavailable'
  | 'confirmation_busy'
  | 'invalid_params'
  | 'internal_error';

export type InteractiveHostPlatform = 'web' | 'ios' | 'android';
export type InteractiveHostTheme = 'light' | 'dark' | 'blue' | (string & {});

export interface InteractiveHostContext {
  platform: InteractiveHostPlatform;
  theme: InteractiveHostTheme;
  tokens: Record<string, string>;
}

export interface InteractiveInitializeParams {
  appInfo?: { name?: string; version?: string };
  protocolVersion?: string;
}

export interface InteractiveInitializeResult {
  protocolVersion: typeof INTERACTIVE_BRIDGE_PROTOCOL;
  mcpAppsCompat: typeof INTERACTIVE_MCP_APPS_COMPAT;
  hostContext: InteractiveHostContext;
  artifact: {
    id: string;
    appId?: string;
    presentation?: 'card' | 'inline';
    agentState?: 'none' | 'publish';
    version?: number;
    title: string;
    assets: InteractiveAssetRef[];
  };
  capabilities: InteractiveCapability[];
}

export interface InteractiveAssetLoadParams {
  attachmentId: string;
}

export interface InteractiveAssetLoadResult {
  url: string;
  mimeType: string;
  name: string;
  size: number;
}

export interface InteractiveAssetReleaseParams {
  url: string;
}

export interface InteractiveConversationAssetItem {
  attachmentId: string;
  name: string;
  mimeType: string;
  size: number;
  createdAt: string;
  messageSeq?: number;
  source: 'message' | 'capability_image' | 'capability_speech';
  meta?: Record<string, unknown>;
}

export interface InteractiveListConversationAssetsParams {
  kind?: 'image' | 'audio' | 'all';
  cursor?: string;
  limit?: number;
}

export interface InteractiveListConversationAssetsResult {
  assets: InteractiveConversationAssetItem[];
  nextCursor?: string;
}

export interface InteractiveStateResult {
  state: Record<string, unknown>;
  revision: number;
  updatedAt?: string;
}

export interface InteractiveStateSaveParams {
  state: Record<string, unknown>;
  expectedRevision?: number;
}

export interface InteractiveChatComposeParams {
  text: string;
  attachmentIds?: string[];
  context?: unknown;
}

export interface InteractiveUiMessageParams {
  content: Array<{ type: 'text'; text: string }>;
  _meta?: {
    attachmentIds?: string[];
    context?: unknown;
  };
}

export interface InteractiveToolCallParams {
  name: InteractiveCapability;
  arguments: Record<string, unknown>;
  _meta: {
    idempotencyKey: string;
  };
}

export interface InteractiveBridgeMethodMap {
  'ui/initialize': { params: InteractiveInitializeParams; result: InteractiveInitializeResult };
  'nilo/assets/load': { params: InteractiveAssetLoadParams; result: InteractiveAssetLoadResult };
  'nilo/assets/release': { params: InteractiveAssetReleaseParams; result: { released: boolean } };
  'nilo/assets/list-conversation': { params: InteractiveListConversationAssetsParams; result: InteractiveListConversationAssetsResult };
  'nilo/state/get': { params: Record<string, never>; result: InteractiveStateResult };
  'nilo/state/save': { params: InteractiveStateSaveParams; result: { revision: number; updatedAt: string } };
  'nilo/chat/compose': { params: InteractiveChatComposeParams; result: { composed: true } };
  'ui/message': { params: InteractiveUiMessageParams; result: { sent: true; messageId: string } };
  'nilo/capabilities/list': { params: Record<string, never>; result: { capabilities: InteractiveCapability[] } };
  'tools/call': { params: InteractiveToolCallParams; result: Record<string, unknown> };
}

export type InteractiveBridgeMethod = keyof InteractiveBridgeMethodMap;

export type InteractiveHostNotification =
  | { jsonrpc: '2.0'; method: 'ui/notifications/host-context-changed'; params: InteractiveHostContext }
  | { jsonrpc: '2.0'; method: 'nilo/notifications/state-changed'; params: InteractiveStateResult };

export interface InteractiveJsonRpcRequest<M extends InteractiveBridgeMethod = InteractiveBridgeMethod> {
  jsonrpc: '2.0';
  id: string | number;
  method: M;
  params?: InteractiveBridgeMethodMap[M]['params'];
}

export interface InteractiveJsonRpcError {
  code: number;
  message: string;
  data?: {
    errorCode: InteractiveBridgeErrorCode;
    [key: string]: unknown;
  };
}

export interface InteractiveJsonRpcResponse<R = unknown> {
  jsonrpc: '2.0';
  id: string | number;
  result?: R;
  error?: InteractiveJsonRpcError;
}

export type InteractiveGuestNotification = {
  jsonrpc: '2.0';
  method: 'ui/notifications/size-changed';
  params: { height: number };
};

export type InteractiveSharedState = {
  content: Record<string, unknown>;
  view: Record<string, unknown>;
};
export type InteractiveViewSaveParams = {
  state: Pick<InteractiveSharedState, 'view'>;
  expectedRevision: number;
};

export type AppStateArgs =
  | { action: 'get'; artifactAttachmentId: string }
  | { action: 'publish'; artifactAttachmentId: string; expectedVersion: number;
      expectedRevision: number; operationId: string; content: Record<string, unknown> };

export interface AppStateReceipt {
  appId: string;
  artifactAttachmentId: string;
  version: number;
  revision: number;
  updatedAt?: string;
}

export interface AppStateRead extends AppStateReceipt {
  content: Record<string, unknown>;
}

export function normalizeInteractiveOptions(app: {
  appId?: string; presentation?: unknown; agentState?: unknown;
}) {
  const { presentation = 'card', agentState = 'none' } = app;
  if (presentation !== 'card' && presentation !== 'inline') throw new TypeError('presentation');
  if (agentState !== 'none' && (agentState !== 'publish' || !app.appId ||
      !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(app.appId))) throw new TypeError('agentState');
  return { presentation, agentState } as const;
}

export const INTERACTIVE_MAX_CONTENT_BYTES = 64 * 1024;

export function validateAppStateArgs(raw: unknown): AppStateArgs {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new TypeError('appState');
  const obj = raw as Record<string, unknown>;
  const { action, artifactAttachmentId, expectedVersion, expectedRevision, operationId, content } = obj;
  if (typeof artifactAttachmentId !== 'string' ||
      !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(artifactAttachmentId)) {
    throw new TypeError('artifactAttachmentId');
  }
  const id = artifactAttachmentId.toLowerCase();
  if (action === 'get' && Object.keys(obj).length === 2) return { action, artifactAttachmentId: id };
  if (action !== 'publish' || Object.keys(obj).length !== 6 ||
      typeof expectedVersion !== 'number' || !Number.isInteger(expectedVersion) ||
      expectedVersion < 1 || expectedVersion > 2147483647 ||
      typeof expectedRevision !== 'number' || !Number.isSafeInteger(expectedRevision) || expectedRevision < 0 ||
      typeof operationId !== 'string' || !/^[!-~]{1,128}$/.test(operationId) ||
      !content || typeof content !== 'object' || Array.isArray(content)) throw new TypeError('appState');
  const encoded = JSON.stringify(content);
  if (!encoded?.startsWith('{')) throw new TypeError('content');
  if (new TextEncoder().encode(encoded).length > INTERACTIVE_MAX_CONTENT_BYTES) throw new RangeError('state_too_large');
  return { action, artifactAttachmentId: id, operationId, expectedVersion, expectedRevision,
    content: content as Record<string, unknown> };
}
