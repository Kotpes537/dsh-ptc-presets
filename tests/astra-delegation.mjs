import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

const load = relative => import(pathToFileURL(resolve(process.argv[2], relative)).href);
const { delegationLimit } = await load('ptc-astra/delegation-policy.mjs');
const { apply: budget } = await load('ptc-astra/delegation-budget.mjs');
const { apply: full } = await load('ptc-workflow/full-prompts/index.mjs');
const { apply: adapted } = await load('ptc-workflow/index.mjs');
const route = { provider: 'test', model: 'deepseek-v4-pro' };
assert.equal(delegationLimit(route, 'max', 'astra-6-2-full'), 3);
assert.equal(delegationLimit({ model: 'gpt-6.3-astra' }, 'max'), 4);
{
  const sections = [];
  const ctx = {
    systemPrompt: {
      getSectionOrder: () => 0, getContextOrder: () => 0,
      section: item => sections.push(item), context: () => {},
    },
    on: () => {},
  };
  adapted(ctx, { variant: 'glm-5-4' });
  assert.equal(sections.length, 2);
  assert.ok(sections[1].text.includes('checklist'));
}
{
  const preset = 'glm-5-4';
  const selection = { provider: 'test', model: 'deepseek-v4-pro', reasoningEffort: 'high' };
  const agent = { session: { header: {} }, model: { current: () => selection } };
  const signal = new AbortController().signal;
  const children = [];
  let admit;
  budget({
    llm: { resolveModelInfo: async () => ({ reasoning: { defaultEffort: 'max' } }) },
    on: (event, handler) => { if (event === 'tools/execute') admit = handler; },
    agentPresets: { composedPreset: () => preset },
    subagents: { rootOf: () => agent, listDescendants: async () => children },
  });
  for (const [effort, limit] of [['high', 2], ['max', 3]]) {
    selection.reasoningEffort = effort;
    children.length = 0;
    const calls = Array.from({ length: limit + 1 }, (_, i) =>
      admit({ name: 'subagent', agent, signal }, async () => {
        await Promise.resolve();
        children.push({ activity: 'running' });
      }));
    const results = await Promise.allSettled(calls);
    assert.equal(children.length, limit);
    assert.ok(results.slice(0, limit).every(item => item.status === 'fulfilled'));
    assert.match(results[limit].reason.message, new RegExp(limit + ' активных субагентов'));
  }
}

for (const preset of ['astra-6-3', 'astra-6-3-full']) {
  let render, admit, assemble;
  const sections = [];
  const ctx = {
    llm: { resolveModelInfo: async () => ({ reasoning: { defaultEffort: 'max' } }) },
    tools: { get: key => key === 'subagent' },
    systemPrompt: {
      getSectionOrder: () => 0, getContextOrder: () => 0,
      context: item => { render = item; }, section: item => sections.push(item),
    },
    on: (event, handler) => {
      if (event === 'tools/execute') admit = handler;
      if (event === 'system-prompt/assemble') assemble = handler;
    },
  };
  if (preset.endsWith('full')) {
    full(ctx, { source: 'openai-astra-6-3' });
    assert.equal(sections[1].name, 'ptc-full:archived-system');
    assert.ok(sections[1].text.includes('# Personality'));
    assert.ok(!sections[1].text.includes('# Codex desktop context'));
  } else {
    adapted(ctx, { variant: 'openai-astra-6-3' });
    assert.ok(sections[1].text.includes('same criteria'));
  }
  for (const model of [route.model, 'claude-opus-5-5']) {
    for (const [effort, limit] of [['high', 2], ['max', 4], [undefined, 4]]) {
      const selection = { ...route, model, reasoningEffort: effort };
      const agent = { session: { header: {} }, model: { current: () => selection } };
      const signal = new AbortController().signal;
      const context = { agent, modelSelection: selection, signal };
      const { contexts } = await assemble({}, context, async () => ({
        contexts: [{ name: render.name, text: render.text(context) }],
      }));
      assert.ok(contexts[0].text.includes('в этой задаче: ' + limit + '.'));
      assert.equal(render.text({ ...context, agent: { session: { header: { origin: 'subagent' } } } }), '');
      assert.equal(render.text({ ...context, modelSelection: { ...selection, reasoningEffort: 'medium' } }), '');

      const children = [];
      ctx.agentPresets = { composedPreset: () => preset };
      ctx.subagents = { rootOf: () => agent, listDescendants: async () => children };
      budget(ctx);
      const calls = Array.from({ length: limit + 1 }, (_, i) =>
        admit({ name: i % 2 ? 'subagent_fork' : 'subagent', agent, signal }, async () => {
          await Promise.resolve();
          children.push({ activity: 'running' });
        }));
      const results = await Promise.allSettled(calls);
      assert.equal(children.length, limit);
      assert.ok(results.slice(0, limit).every(item => item.status === 'fulfilled'));
      assert.match(results[limit].reason.message, new RegExp(limit + ' активных субагентов'));
      children[0].activity = 'idle';
      assert.equal(await admit({ name: 'subagent', agent, signal }, async () => 'ok'), 'ok');
    }
  }
}
console.log('Astra 6.3: both adapters, lead only, High/Max/default guidance and concurrent admissions OK');
