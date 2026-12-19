// CC Wire Analyzer read-only header passthrough plugin for DeepSeek Harness (dsh 0.3+).
//
// Contributes only factual session, parent-session, and compaction headers:
//   - x-deepseek-harness-session-id
//   - x-deepseek-harness-parent-session-id
//   - x-deepseek-harness-compact
// Never mutates prompts, system instructions, tools, model parameters, or credentials.

const HEADER_VALUE = /^[\x21-\x7e](?:[\t\x20-\x7e]*[\x21-\x7e])?$/u;

export const name = 'ccwa-wire-headers';

function validHeaderValue(value) {
  return typeof value === 'string' && HEADER_VALUE.test(value) ? value : undefined;
}

/**
 * Look up the direct parent session ID for a subagent session from the live
 * dsh agent registry. Returns undefined for top-level or unknown sessions.
 */
export function resolveParentSession(ctx, sessionId) {
  const sid = validHeaderValue(sessionId === undefined ? undefined : String(sessionId));
  if (!sid) return undefined;
  const agents = typeof ctx?.get === 'function' ? ctx.get('agents') : ctx?.agents;
  const header = agents?.get?.(sid)?.session?.header;
  if (!header || header.origin !== 'subagent') return undefined;
  const parent = validHeaderValue(header.parentSession === undefined ? undefined : String(header.parentSession));
  if (!parent || parent === sid) return undefined;
  return parent;
}

/**
 * Apply CCWA session/subagent/compaction headers onto a pi-ai request Headers
 * object without overwriting existing explicit values or attribution headers.
 */
export function applyPiAiHeaders(ctx, request, headers) {
  const sid = validHeaderValue(request?.sessionId === undefined ? undefined : String(request.sessionId));
  if (sid && !headers.has('x-deepseek-harness-session-id')) {
    headers.set('x-deepseek-harness-session-id', sid);
  }
  if (sid && !headers.has('x-deepseek-harness-parent-session-id')) {
    const parent = resolveParentSession(ctx, sid);
    if (parent) headers.set('x-deepseek-harness-parent-session-id', parent);
  }
  if (request?.purpose === 'compaction' && !headers.has('x-deepseek-harness-compact')) {
    headers.set('x-deepseek-harness-compact', '1');
  }
  return headers;
}

export function apply(ctx) {
  // 1. Third-party / pi-ai provider routes (e.g. GLM, OpenAI, Anthropic, custom):
  //    dsh-llm-pi-ai invokes the synchronous waterfall `llm-pi-ai/request-headers`.
  ctx.on('llm-pi-ai/request-headers', (request, _headers, next) => {
    const out = next();
    return applyPiAiHeaders(ctx, request, out);
  });

  // 2. Official DeepSeek Messages API routes (dsh-llm-deepseek / account / api-key):
  //    dsh-llm-deepseek already emits x-deepseek-harness-session-id and
  //    x-deepseek-harness-compact natively; register only the parent-session header.
  if (typeof ctx.inject === 'function') {
    ctx.inject(['deepseekLlmApiExtensions'], (extCtx) => {
      const registry = extCtx.deepseekLlmApiExtensions;
      if (registry && typeof registry.registerHeader === 'function') {
        registry.registerHeader('x-deepseek-harness-parent-session-id', {
          value(request) {
            return resolveParentSession(ctx, request?.sessionId);
          },
        });
      }
    });
  }
}

export default { name, apply };
