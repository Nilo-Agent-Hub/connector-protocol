// SPDX-License-Identifier: MIT
/** Permanent work failure/rejection code when a host confirms a referenced native session no longer exists. */
export const WORK_ERROR_SESSION_MISSING = 'session_missing' as const;
export type WorkErrorCode = 'unsupported_kind' | 'agent_unavailable' | 'digest_mismatch' | 'cancelled' | typeof WORK_ERROR_SESSION_MISSING | (string & {});

/** Fallback policy when a topic's referenced native session cannot be recovered. */
export type SessionMissingPolicy = 'require_decision' | 'new_session_with_notice';
export const sessionMissingPolicies: readonly SessionMissingPolicy[] = ['require_decision', 'new_session_with_notice'];

/** NCP 1.x mirror-sync write operations deprecated and removed from the NCP 2.0 minimal pointer contract. */
export const NCP2_RETIRED_MIRROR_OPS = ['coding.session.upsert', 'catalog.upsert', 'native.ingest'] as const;
export type Ncp2RetiredMirrorOp = typeof NCP2_RETIRED_MIRROR_OPS[number];

/** Behavioral declaration of how an agent handles reference-dispatched session recovery. Grants no Hub capability. */
export type SessionRecoveryCapability =
  | {
      /** True when the host/agent can resume an existing native session by opaque sessionRef. */
      resumeByRef: true;
      /** Policy when the native session is confirmed missing; defaults to 'require_decision' (never silent rebinding). */
      onMissing?: 'require_decision';
    }
  | {
      /** False when reference-based native resume is unavailable on this host/agent. */
      resumeByRef: false;
      /** Policy when the prior session cannot be recovered; defaults to 'new_session_with_notice'. */
      onMissing?: SessionMissingPolicy;
    };

/** Public NCP manifest; the server validates the versioned JSON Schema contract. */
export interface ConnectorManifest {
  schemaVersion: 1;
  id: string;
  name: string;
  version: string;
  protocol: { major: number; minor: number };
  capabilities: string[];
  sessionRecovery?: SessionRecoveryCapability;
}

/** NCP 2.0 minimal pointer-contract agent entry in `hello` / `agent.attach`. */
export interface Ncp2HelloAgent {
  agentId: string;
  instanceId: string;
  declaration: ConnectorManifest;
  ready: boolean;
  sessionRecovery?: SessionRecoveryCapability;
  config?: Record<string, number>;
  credits?: Record<string, number>;
  unsettled?: Array<{ workId: string; claimKey: string; state: 'received' | 'running' | 'done'; outcome?: 'completed' | 'failed' | 'unknown' }>;
}

/** Reference-dispatch pointer fields carried on NCP 2.0 `work.offer` `data`. */
export type Ncp2WorkPointerData =
  | { sessionRef?: string; newSession?: never }
  | { newSession: true; sessionRef?: never };

/** NCP 2.0 `work.receipt` payload. */
export interface Ncp2WorkReceiptPayload {
  workId: string;
  claimKey: string;
  digest: string;
  outcome: 'received' | 'rejected';
  code?: WorkErrorCode;
}

/** NCP 2.0 `work.settle` payload. */
export interface Ncp2WorkSettlePayload {
  workId: string;
  claimKey: string;
  outcome: 'completed' | 'failed' | 'unknown';
  reason?: WorkErrorCode;
  resultDigest?: string;
  result?: Record<string, unknown> & { sessionRef?: string };
}

/** Validates a decoded sessionRecovery object; returns null when valid or the offending field name. */
export function sessionRecoveryError(value: unknown): string | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return 'sessionRecovery';
  const obj = value as Record<string, unknown>;
  for (const key of Object.keys(obj)) {
    if (key !== 'resumeByRef' && key !== 'onMissing') return 'sessionRecovery';
  }
  if (typeof obj.resumeByRef !== 'boolean') return 'sessionRecovery';
  if ('onMissing' in obj) {
    if (obj.onMissing !== 'require_decision' && obj.onMissing !== 'new_session_with_notice') return 'sessionRecovery';
    if (obj.resumeByRef === true && obj.onMissing === 'new_session_with_notice') return 'sessionRecovery';
  }
  return null;
}

/** Returns the effective missing-session policy after validating sessionRecovery. */
export function effectiveSessionMissingPolicy(recovery: SessionRecoveryCapability): SessionMissingPolicy {
  const err = sessionRecoveryError(recovery);
  if (err) throw new Error(`Invalid ${err}`);
  return recovery.onMissing ?? (recovery.resumeByRef ? 'require_decision' : 'new_session_with_notice');
}

/** True when op is an NCP 1.x mirror-sync write operation retired from NCP 2.0. */
export function isNcp2RetiredMirrorOp(op: string): op is Ncp2RetiredMirrorOp {
  return (NCP2_RETIRED_MIRROR_OPS as readonly string[]).includes(op);
}

/** Capability descriptions explain the actual grant, independent of Agent brands. */
export const connectorCapabilityLabels: Readonly<Record<string, string>> = {
  'channel.receive': '接收发给此 Agent 的消息',
  'channel.send': '在此 Agent 的话题中回复',
  'channel.stream': '更新此 Agent 的流式回复',
  'conversation.create': '主动创建此 Agent 的话题',
  'profile.write': '修改此 Agent 的名称和头像',
  'channel.attachments': '收发此 Agent 的附件',
  'channel.interactions': '处理原生审批、确认和提问',
  'channel.metadata': '同步工具进度与消息状态',
  'runtime.manage': '管理此 Agent 的运行环境',
  'native.sessions': '同步和连接原生会话',
  'coding.sessions': '同步执行会话与项目',
  'coding.actions': '领取执行控制指令',
  'coding.approvals': '请求与同步操作审批',
  'files.read': '读取经授权的工作区文件',
  'files.write': '传输文件到授权工作区',
  'media.generate': '使用已配置的图片和语音服务',
  'questions': '提问并接收用户回答',
  'agent.delegation': '委派任务给其他 Agent',
  'notify': '向负责人发送通知',
  'automation.wakeup': '安排后续提醒',
  'space.items': '处理空间事项',
  'space.context': '读取与更新空间上下文',
  'bot.self': '查看和更新当前助手手上的事',
  'space.issues.v1': '读写空间开放事项与协作',
  'turn.artifacts': '声明并交付本轮产物文件',
  'interactive.state': '发布交互画板内容',
  'conversation.read': '读取会话列表与消息内容',
  'stickers': '使用与注册贴纸',
};

/** Capability authorization never depends on a provider or display brand. */
export function hasCapability(manifest: ConnectorManifest | null | undefined, capability: string): boolean {
  return manifest?.capabilities.includes(capability) === true;
}
