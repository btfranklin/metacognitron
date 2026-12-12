import type { Agent } from './types';

export type AgentShape = 'shard' | 'octahedron' | 'dodecahedron' | 'icosahedron' | 'tetrahedron' | 'prism' | 'cube';

const roles = new Map<string, AgentShape>([
  ['coordinator', 'octahedron'], ['lead', 'octahedron'],
  ['builder', 'shard'], ['developer', 'shard'], ['engineer', 'shard'],
  ['researcher', 'icosahedron'], ['analyst', 'icosahedron'],
  ['reviewer', 'dodecahedron'], ['editor', 'dodecahedron'],
  ['tester', 'tetrahedron'], ['verifier', 'tetrahedron'],
  ['designer', 'prism'], ['writer', 'prism'],
]);

export function shapeForAgent({ role, name }: Pick<Agent, 'role' | 'name'>): AgentShape {
  // Delegated workers have a generic role and a job title such as "Simulation reviewer".
  const title = role.trim().toLowerCase() === 'worker' ? name : role;
  for (const word of title.toLowerCase().split(/[^a-z]+/).reverse()) {
    const shape = roles.get(word);
    if (shape) return shape;
  }
  return 'cube';
}

// Each family runs from its flagship (light) to its smaller models (saturated).
// Keep the order consistent across missions, even when only one model is available.
const families: Record<string, Record<string, number>> = {
  openai: {
    'gpt-6.3-astra': 0x9bffe5, 'gpt-6.2-sol': 0x3ae2bb,
    'gpt-6.1-terra': 0x0cba99, 'gpt-6-luna': 0x008e79,
  },
  google: {
    'gemini-4-carbon': 0xb0ddff, 'gemini-4-argon': 0x69b1ff,
    'gemini-4-neon': 0x4087ff, 'gemini-4-hydrogen': 0x3655d9,
  },
  anthropic: {
    'claude-fable-5.2': 0xffceb0, 'claude-opus-5.5': 0xff926d,
    'claude-sonnet-5.5': 0xfa6145, 'claude-haiku-5.5': 0xd43a33,
  },
  mistralai: { 'mistral-large-4-0': 0xffde54 },
  moonshotai: { 'kimi-k3.1-pro': 0xff75c4 },
  'z-ai': { 'glm-5.3': 0xbd8aff },
  deepseek: { 'deepseek-v4.1-flash-1017': 0x56dafa },
  openrouter: { 'auto-code': 0xc5ee6c },
};

export function displayModel(agent: Pick<Agent, 'model' | 'last_reply_model'>) {
  return agent.model === 'openrouter/auto-code' && agent.last_reply_model
    ? agent.last_reply_model : agent.model;
}

export function modelColor(model = ''): number {
  const parts = model.toLowerCase().split('/');
  const id = parts.pop()!.replace(/-\d{8}$/, '');
  const provider = parts.pop();
  if (provider && Object.hasOwn(families, provider) && provider !== 'openrouter') {
    const shades = families[provider];
    if (Object.hasOwn(shades, id)) return shades[id];
    const colors = Object.values(shades);
    return colors[Math.floor(colors.length / 2)];
  }
  for (const shades of Object.values(families)) {
    if (Object.hasOwn(shades, id)) return shades[id];
  }
  return 0xaab6c7;
}
