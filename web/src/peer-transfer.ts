import type { SwarmEvent } from './types';

export type PeerTransfer = {
  id: number;
  kind: 'Assignment' | 'Message' | 'Result';
  sender: string;
  recipient: string;
  senderRun: string | null | undefined;
  recipientRun: string | null | undefined;
  text: string;
  excerpt?: string;
};

export const peerTransferColors: Record<PeerTransfer['kind'], number> = {
  Assignment: 0xf4b579,
  Message: 0x91daf4,
  Result: 0x9fe3ba,
};

function runId(value: unknown): string | null | undefined {
  return typeof value === 'string' || value === null ? value : undefined;
}

export function peerTransfer(event: SwarmEvent): PeerTransfer | undefined {
  const { id, kind, agent_id: agent, payload } = event;
  if (!agent) return;
  if (kind === 'team.assigned' && typeof payload.target === 'string' && typeof payload.task === 'string') {
    return { id, kind: 'Assignment', sender: agent, recipient: payload.target,
      senderRun: runId(payload.run_id), recipientRun: runId(payload.target_run_id), text: payload.task };
  }
  if (kind === 'agent.observation' && typeof payload.sender === 'string' && typeof payload.text === 'string') {
    const excerpt = typeof payload.result_excerpt === 'string' ? payload.result_excerpt : undefined;
    return { id, kind: excerpt === undefined ? 'Message' : 'Result', sender: payload.sender, recipient: agent,
      senderRun: runId(payload.sender_run_id), recipientRun: runId(payload.run_id), text: payload.text, excerpt };
  }
}
