export type AgentStatus = 'idle' | 'thinking' | 'reading' | 'writing' | 'running' | 'editing_context' | 'sharing' | 'paused' | 'completed' | 'cancelled' | 'error' | 'blocked';
export interface AgentMessage { role: 'user' | 'assistant'; text: string; time: string }
export interface RunOptions { model: string; web_search: boolean; max_calls: number; max_cost_usd: string }
export interface TaskModel { id: string; route: string | null; web_search: boolean }
export interface TaskOptions { default_model: string; models: TaskModel[]; max_calls: number; max_cost_usd: string }
export interface Agent {
  root_run_id?: string | null; root_task?: string | null; parent?: string | null;
  run_options?: RunOptions;
  last_reply_model?: string | null;
  id: string; run_id?: string | null; name: string; role: string; model?: string; status: AgentStatus; task: string; result: string;
  error: string | null; context_tokens: number; context_limit: number; calls: number;
  cost_usd: string; unpriced_calls: number; messages: AgentMessage[]; activity: string;
}
export interface SharedEntry { key: string; text: string; owner: string | null; revision: number; run_id?: string | null }
export interface SwarmEvent { id: number; kind: string; agent_id: string | null; time: string; text: string; payload: Record<string, unknown> }
export interface ExpenseSummary { total_usd: string; calls: number; input_tokens: number; output_tokens: number; cached_input_tokens: number; unpriced_calls: number }
export interface SwarmState {
  missions?: Mission[];
  task_options?: TaskOptions;
  workspace: string; model: string; routing_policy: string; provider_ready: boolean; allow_shell: boolean;
  agents: Agent[]; shared: SharedEntry[]; expenses: ExpenseSummary; events: SwarmEvent[];
  summary_expense_revision: number;
  limits: { max_agents: number; swarm_budget_usd: string };
}
export interface AgentContext { protected: string; working: string; revision: number; artifacts: string[] }
export interface ExpenseRecord { [key: string]: unknown }
export interface ExpensesResponse { summary: ExpenseSummary; records: ExpenseRecord[] }
export interface ExpenseSnapshot extends ExpensesResponse {
  summary_expenses: ExpensesResponse;
  combined_usd: string | null;
}

export interface Mission {
  id: string;
  task: string;
  agents: (Pick<Agent, 'id' | 'name' | 'role' | 'task' | 'status' | 'model'> & {run_id: string})[];
  status: string;
  updated_at: string;
  last_event_id: number;
}
