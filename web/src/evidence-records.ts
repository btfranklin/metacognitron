import type { SwarmEvent } from './types';

export type Layer = 'tool' | 'context' | 'request';
export type Plate = {
  id: number;
  layer: Layer;
  title: string;
  detail: string;
  text: string;
  before?: string;
  preview?: string;
  heading?: string;
  artifact?: string;
  sourceEventId?: number;
  assignmentReceipt?: boolean;
};
export type Source = { url: string; title: string; domain: string };
export type Search = { id: number; relatedIds: number[]; runId: string; requestId: string; sources: Source[] };

const text = (value: unknown): string => typeof value === 'string' ? value : '';

export function evidenceFrom(event: SwarmEvent): Plate | undefined {
  const p = event.payload;
  const revision = typeof p.revision === 'number' ? `rev ${p.revision}` : '';
  if (event.kind === 'tool.completed' && typeof p.result === 'string') {
    const plate: Plate = {
      id: event.id, layer: 'tool', title: text(p.path) || text(p.tool),
      detail: text(p.tool), text: p.result, artifact: text(p.artifact),
    };
    if (p.tool === 'publish_context' || p.tool === 'delegate_task' || p.tool === 'assign_task') {
      try {
        const entry = JSON.parse(p.result);
        if (p.tool === 'publish_context' && typeof entry?.key === 'string' && typeof entry?.text === 'string') {
          plate.heading = 'Shared note';
          plate.title = entry.key;
          plate.preview = entry.text;
        }
        if (p.tool !== 'publish_context' && typeof entry?.agent_id === 'string' && entry.agent_id) {
          plate.assignmentReceipt = true;
        }
      } catch { /* Keep the tool result as it was recorded. */ }
    }
    return plate;
  }
  if (event.kind === 'context.edited' && typeof p.after === 'string') {
    return {
      id: event.id, layer: 'context', title: 'Working context', detail: revision,
      text: p.after, before: text(p.before),
      sourceEventId: typeof p.source_event_id === 'number' ? p.source_event_id : undefined,
    };
  }
  if (event.kind === 'model.request' && typeof p.excerpt === 'string' && p.excerpt.length) {
    return {
      id: event.id, layer: 'request', title: 'Model request',
      detail: [text(p.model), revision].filter(Boolean).join(' · '), text: p.excerpt,
      sourceEventId: typeof p.source_event_id === 'number' ? p.source_event_id : undefined,
    };
  }
  return undefined;
}

export function plateExcerpt(plate: Plate, retained?: string): string {
  if (plate.preview !== undefined) return plate.preview;
  if (plate.detail !== 'read_file') return plate.text;
  const lines = [...plate.text.matchAll(/^\d+: (.+)$/gm)].map((match) => match[1].trim());
  const quoted = [...(retained ?? '').matchAll(/`([^`]+)`/g)]
    .map((match) => match[1])
    .filter((quote) => quote.length >= 6)
    .sort((left, right) => right.length - left.length);
  for (const quote of quoted) {
    const line = lines.find((value) => value.includes(quote));
    if (line) return line;
  }
  return lines[0] ?? plate.text;
}

export function searchFrom(event: SwarmEvent): Search | undefined {
  if (event.kind !== 'web.search' || !event.agent_id || typeof event.payload.run_id !== 'string') return;
  const sources = new Map<string, Source>();
  for (const items of [event.payload.citations, event.payload.sources]) {
    if (!Array.isArray(items)) continue;
    for (const item of items) {
      if (item === null || typeof item !== 'object' || typeof item.url !== 'string') continue;
      try {
        const url = new URL(item.url);
        if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) continue;
        if (!sources.has(url.href)) {
          sources.set(url.href, { url: url.href, title: text(item.title), domain: url.hostname });
        }
      } catch {
        continue;
      }
    }
  }
  return {
    id: event.id, relatedIds: [event.id], runId: event.payload.run_id,
    requestId: text(event.payload.request_id), sources: [...sources.values()],
  };
}
