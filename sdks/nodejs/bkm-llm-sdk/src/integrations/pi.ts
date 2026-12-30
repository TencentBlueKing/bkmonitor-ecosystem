// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { runtime, traceContext } from '../context';
import { observe } from '../messages';
import { AgentRun, blocks } from './events';

type PiMessage = {
  role: string;
  content?: string | Parameters<typeof blocks>[0];
  model?: string;
  provider?: string;
  responseModel?: string;
  responseId?: string;
  stopReason?: string;
  toolCallId?: string;
  usage?: { input: number; output: number; cacheRead: number; cacheWrite: number; reasoning?: number };
};
function inputMessage(msg: PiMessage) {
  const parts =
    typeof msg.content === 'string' ? [{ type: 'text', content: msg.content }] : blocks(msg.content);
  return msg.role === 'toolResult'
    ? { role: 'tool', tool_call_id: msg.toolCallId, content: parts }
    : { role: msg.role, parts };
}

type Event = {
  type: string;
  message?: PiMessage;
  assistantMessageEvent?: { type: string; delta?: string };
  parentToolCallId?: string;
  toolCallId?: string;
  toolName?: string;
  args?: unknown;
  result?: unknown;
  isError?: boolean;
};
type Listener = (event: { type: string }) => void;
type Agent = {
  streamFunction?: (...args: any[]) => any;
  subscribe: (listener: Listener) => () => void;
  sessionId?: string;
  state?: { model?: { id: string; provider: string } };
};
const eventTypes = [
  'agent_start',
  'turn_start',
  'message_start',
  'message_update',
  'message_end',
  'tool_execution_start',
  'tool_execution_end',
  'agent_end',
] as const;
type Extension = { on(name: (typeof eventTypes)[number], listener: Listener): void | (() => void) };
type ExtensionContext = {
  sessionManager?: { getSessionId(): string };
  model?: { id: string; provider: string };
};
const subscriptions = new WeakMap<object, () => void>();

/** Attach once to an Agent Core instance or to Pi's extension API. */
export function instrumentPi(pi: Agent | Extension, name = 'pi'): () => void {
  const existing = subscriptions.get(pi);
  if (existing) return existing;
  let run: AgentRun | undefined;
  // Extensions expose only incremental events. Agent Core supplies the transformed request directly.
  const agent = 'subscribe' in pi ? pi : undefined;
  const stream = agent?.streamFunction;
  const history: unknown[] | undefined = stream ? undefined : [];
  let result: unknown;
  let failure: string | undefined;
  let active = true;
  function finish(error?: string) {
    run?.end(error ? undefined : result, error ?? failure);
    run = undefined;
    if (history) history.length = 0;
    result = undefined;
    failure = undefined;
  }
  function onMessage(run: AgentRun, event: Event) {
    const msg = event.message;
    if (event.type === 'message_start') {
      if (msg?.role !== 'assistant') return;
      if (!run.model) run.modelStart(msg.model, msg.provider);
      if (runtime.options.captureContent !== false && history) run.model?.input({ messages: history });
      return;
    }
    const delta = event.assistantMessageEvent;
    if (delta?.delta && ['text_delta', 'thinking_delta', 'toolcall_delta'].includes(delta.type))
      run.model?.firstOutput();
  }
  function endMessage(run: AgentRun, msg: PiMessage) {
    const entry = runtime.options.captureContent !== false ? inputMessage(msg) : undefined;
    if (entry) {
      history?.push(entry);
      if (msg.role === 'user') run.root?.input([entry]);
    }
    if (msg.role !== 'assistant') return;
    const parts = entry?.parts ?? [];
    const u = msg.usage;
    // Pi reports uncached input separately. Reasoning is already part of output.
    const usage = u && {
      input_tokens: u.input + (u.cacheRead ?? 0) + (u.cacheWrite ?? 0),
      output_tokens: u.output,
      cache_read_input_tokens: u.cacheRead,
      cache_creation_input_tokens: u.cacheWrite,
      completion_tokens_details: { reasoning_tokens: u.reasoning },
    };
    failure = msg.stopReason === 'error' || msg.stopReason === 'aborted' ? msg.stopReason : undefined;
    result = [{ role: 'assistant', parts }];
    run.modelEnd(
      {
        id: msg.responseId,
        model: msg.responseModel ?? msg.model,
        usage,
        parts,
        finishReason: msg.stopReason === 'toolUse' ? 'tool_call' : msg.stopReason,
      },
      failure,
    );
  }
  function handle(event: Event, ctx?: ExtensionContext) {
    if (!active || !runtime.tracer) return;
    if (event.type === 'agent_start') {
      finish('interrupted');
      const sessionId = ctx?.sessionManager?.getSessionId() ?? agent?.sessionId;
      run = traceContext({ sessionId, asBaggage: false }, () => new AgentRun(name));
      return;
    }
    if (!run) return;
    switch (event.type) {
      case 'turn_start':
        const model = ctx?.model ?? agent?.state?.model;
        run.modelStart(model?.id, model?.provider);
        break;
      case 'message_start':
      case 'message_update':
        onMessage(run, event);
        break;
      case 'message_end':
        if (event.message) endMessage(run, event.message);
        break;
      case 'tool_execution_start':
        if (event.toolCallId && event.toolName)
          run.toolStart(event.toolCallId, event.toolName, event.args, event.parentToolCallId);
        break;
      case 'tool_execution_end':
        if (event.toolCallId) run.toolEnd(event.toolCallId, event.result, event.isError);
        break;
      case 'agent_end':
        finish();
    }
  }
  const listen = (event: { type: string }, ctx?: ExtensionContext) => observe(() => handle(event, ctx));
  const subscriptionsToRemove: (() => void)[] = [];
  if ('subscribe' in pi) {
    subscriptionsToRemove.push(pi.subscribe((event) => listen(event)));
    if (stream) {
      const wrapped = function (this: unknown, ...args: Parameters<typeof stream>) {
        if (active && run?.model && runtime.options.captureContent !== false) {
          observe(() => run?.model?.input({ messages: args[1].messages.map(inputMessage) }));
        }
        return stream.apply(this, args);
      };
      pi.streamFunction = wrapped;
      subscriptionsToRemove.push(() => {
        if (pi.streamFunction === wrapped) pi.streamFunction = stream;
      });
    }
  } else
    for (const type of eventTypes) {
      const remove = pi.on(type, listen);
      if (typeof remove === 'function') subscriptionsToRemove.push(remove);
    }
  const detach = () => {
    if (!active) return;
    active = false;
    for (const remove of subscriptionsToRemove.splice(0)) remove();
    finish('interrupted');
    subscriptions.delete(pi);
  };
  subscriptions.set(pi, detach);
  return detach;
}
