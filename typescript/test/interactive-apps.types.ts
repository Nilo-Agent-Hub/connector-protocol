// SPDX-License-Identifier: MIT
import type { Attachment, AttachmentArtifactInput, InteractiveMessageContext } from '../contracts/protocol.js';
import type {
  InteractiveBridgeErrorCode,
  InteractiveHostNotification,
  InteractiveInitializeResult,
  InteractiveJsonRpcRequest,
} from '../contracts/interactive-apps.js';

const attachment: Attachment = {
  id: '11111111-1111-4111-8111-111111111111',
  name: 'storyboard.html',
  mimeType: 'text/html',
  size: 2048,
  url: '/api/attachments/11111111-1111-4111-8111-111111111111/content',
  title: 'Storyboard Canvas',
  role: 'interactive',
  app: {
    appId: 'storyboard-canvas',
    presentation: 'inline',
    agentState: 'publish',
    summary: '6 frames',
    version: 2,
    capabilities: ['assets.read', 'chat.compose', 'state.store', 'media.image.generate'],
    assets: [
      {
        id: '22222222-2222-4222-8222-222222222222',
        name: 'frame-1.png',
        mimeType: 'image/png',
        size: 120000,
        alias: 'frame-1',
      },
    ],
  },
};

const bindInput: AttachmentArtifactInput = {
  title: 'Storyboard Canvas',
  role: 'interactive',
  app: {
    appId: 'storyboard-canvas',
    presentation: 'inline',
    agentState: 'publish',
    capabilities: ['ui.message', 'media.image.generate'],
    assetIds: ['22222222-2222-4222-8222-222222222222'],
  },
};

const initReq: InteractiveJsonRpcRequest<'ui/initialize'> = {
  jsonrpc: '2.0',
  id: 1,
  method: 'ui/initialize',
  params: { protocolVersion: '2026-01-26' },
};

const msgReq: InteractiveJsonRpcRequest<'ui/message'> = {
  jsonrpc: '2.0',
  id: 2,
  method: 'ui/message',
  params: {
    content: [{ type: 'text', text: 'Update frame 2 lighting' }],
    _meta: { attachmentIds: ['22222222-2222-4222-8222-222222222222'] },
  },
};

const toolReq: InteractiveJsonRpcRequest<'tools/call'> = {
  jsonrpc: '2.0',
  id: 3,
  method: 'tools/call',
  params: {
    name: 'media.image.generate',
    arguments: { prompt: 'rainy neon street' },
    _meta: { idempotencyKey: 'op-1' },
  },
};

const hostNotice: InteractiveHostNotification = {
  jsonrpc: '2.0',
  method: 'ui/notifications/host-context-changed',
  params: { platform: 'web', theme: 'dark', tokens: { '--canvas': '#181a1e' } },
};

const ctx: InteractiveMessageContext = {
  appId: 'storyboard-canvas',
  artifactAttachmentId: attachment.id,
  selectedAssetIds: ['22222222-2222-4222-8222-222222222222'],
};

const errCode: InteractiveBridgeErrorCode = 'unauthorized_capability';
const initRes: InteractiveInitializeResult = {
  protocolVersion: 'nilo.app/v1',
  mcpAppsCompat: '2026-01-26',
  hostContext: hostNotice.params,
  artifact: { id: attachment.id, appId: 'storyboard-canvas', version: 2, title: 'Storyboard Canvas', assets: [] },
  capabilities: ['assets.read', 'chat.compose', 'state.store'],
};

void [attachment, bindInput, initReq, msgReq, toolReq, ctx, errCode, initRes];
