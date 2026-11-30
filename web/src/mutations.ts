const STORAGE_KEY = 'metacognitron.unknown-actions';
const INSPECTED_KEY = 'metacognitron.inspected-action-records';
export type Resolution = 'completed' | 'not-applied';
export interface MutationRecord {
  id: string;
  path: string;
  body: string;
  submittedAt: string;
  status: 'unknown' | Resolution;
  resolvedAt?: string;
}

interface InspectedRecords {
  raw: string;
  result: string;
  resolvedAt: string;
}

export class UnknownOutcomeError extends Error {}

/** Save the submitted request before sending it. Never replay unresolved work. */
export class MutationJournal {
  private inFlight = new Set<string>();

  raw(): string {
    return localStorage.getItem(STORAGE_KEY) ?? '[]';
  }

  inspectedRecords(): InspectedRecords[] {
    return JSON.parse(localStorage.getItem(INSPECTED_KEY) ?? '[]') as InspectedRecords[];
  }

  archiveInspected(raw: string, result: string): void {
    if (this.raw() !== raw) throw new Error('Saved actions changed. Inspect them again.');
    if (!result.trim()) throw new Error('Record the confirmed outcomes before continuing.');
    const inspected = [...this.inspectedRecords(), { raw, result, resolvedAt: new Date().toISOString() }];
    localStorage.setItem(INSPECTED_KEY, JSON.stringify(inspected));
    localStorage.removeItem(STORAGE_KEY);
  }

  records(): MutationRecord[] {
    let records: unknown;
    try {
      records = JSON.parse(this.raw());
    } catch {
      throw new Error('Saved action records are incomplete. Open Action outcomes to inspect and resolve them.');
    }
    if (!Array.isArray(records) || records.some((record) => (
      !record || typeof record !== 'object'
      || typeof record.id !== 'string' || typeof record.path !== 'string'
      || typeof record.body !== 'string' || typeof record.submittedAt !== 'string'
      || !['unknown', 'completed', 'not-applied'].includes(record.status)
    ))) {
      throw new Error('Saved action records are incomplete. Open Action outcomes to inspect and resolve them.');
    }
    return records as MutationRecord[];
  }

  begin(path: string, body: string): MutationRecord {
    const records = this.records();
    if (records.some((record) => record.status === 'unknown' && record.path === path && record.body === body)) {
      throw new Error('This exact action has an unknown outcome. Open Action outcomes and inspect it before another attempt.');
    }
    const record: MutationRecord = {
      id: crypto.randomUUID(), path, body,
      submittedAt: new Date().toISOString(), status: 'unknown',
    };
    this.save([...records, record]);
    this.inFlight.add(record.id);
    return record;
  }

  finish(id: string): void {
    this.inFlight.delete(id);
  }

  confirm(id: string): void {
    this.save(this.records().filter((record) => record.id !== id));
  }

  resolve(id: string, resolution: Resolution): void {
    if (this.inFlight.has(id)) throw new Error('This request is still in progress. Wait for its response.');
    const records = this.records();
    const record = records.find((item) => item.id === id);
    if (!record || record.status !== 'unknown') throw new Error('This action is already resolved.');
    record.status = resolution;
    record.resolvedAt = new Date().toISOString();
    this.save(records);
  }

  private save(records: MutationRecord[]): void {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(records));
  }
}
