// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { start, type Invocation } from '../wrappers';
import { observe } from '../messages';
import { runtime } from '../context';

type Data = Record<string, unknown>;
type Message = {
  content: unknown;
  getType?: () => string;
  _getType?: () => string;
  tool_call_id?: string;
  tool_calls?: { id?: string; name: string; args: unknown }[];
  response_metadata?: Data;
  usage_metadata?: {
    input_tokens?: number;
    output_tokens?: number;
    input_token_details?: { cache_read?: number; cache_creation?: number };
    output_token_details?: { reasoning?: number };
  };
};
function message(m: Message) {
  const type = m.getType?.() ?? m._getType?.();
  return {
    role: type === 'human' ? 'user' : type === 'ai' ? 'assistant' : type,
    content: m.content,
    tool_call_id: m.tool_call_id,
    tool_calls: m.tool_calls?.map((c) => ({ id: c.id, function: { name: c.name, arguments: c.args } })),
  };
}
// Restrict framework state to messages instead of serializing callback
// managers or arbitrary graph state alongside the conversation.
function chainData(state: Data, field: 'input' | 'output') {
  if (!state || runtime.options.captureContent === false) return;
  if (state[field] !== undefined) return state[field];
  if (!Array.isArray(state.messages)) return;
  return state.messages.map((m) => (m?.getType || m?._getType ? message(m) : m));
}
type Result = {
  generations: { text: string; message?: Message; generationInfo?: Data }[][];
  llmOutput?: Data;
};
function string(value: unknown) {
  return typeof value === 'string' ? value : undefined;
}

// Resolve parent runs by ID: LangChain dispatches callbacks asynchronously.
// Only the outer chain creates a root; LangGraph's internal nodes share it.
export function langChainCallbacks(name = 'langchain') {
  const runs = new Map<string, Invocation>();
  const parents = new Map<string, Invocation>();
  function parent(id?: string) {
    return id ? (runs.get(id) ?? parents.get(id)) : undefined;
  }
  function save(id: string, inv?: Invocation) {
    if (inv) runs.set(id, inv);
  }
  function end(id: string, result?: unknown, error?: string) {
    const inv = runs.get(id);
    runs.delete(id);
    parents.delete(id);
    inv?.end(result, error);
  }
  function fail(error: unknown, id: string) {
    observe(() => end(id, undefined, error instanceof Error ? error.constructor.name : 'Error'));
  }
  function model(
    id: string,
    pid: string | undefined,
    extra: Data | undefined,
    metadata: Data | undefined,
    input: unknown,
  ) {
    const params = extra?.invocation_params as Data | undefined;
    save(
      id,
      start(
        'chat',
        { model: string(metadata?.ls_model_name ?? params?.model), provider: string(metadata?.ls_provider) },
        [{ messages: input }],
        parent(pid)?.ctx,
      ),
    );
  }
  return {
    handleChainStart(_chain: unknown, inputs: Data, id: string, pid?: string) {
      observe(() => {
        const outer = parent(pid);
        if (outer) parents.set(id, outer);
        else save(id, start('invoke_agent', { name }, [chainData(inputs, 'input')]));
      });
    },
    handleChainEnd(outputs: Data, id: string) {
      observe(() => end(id, chainData(outputs, 'output')));
    },
    handleChainError(error: unknown, id: string) {
      fail(error, id);
    },
    handleChatModelStart(
      _llm: unknown,
      messages: Message[][],
      id: string,
      pid?: string,
      extra?: Data,
      _tags?: string[],
      metadata?: Data,
    ) {
      observe(() =>
        model(
          id,
          pid,
          extra,
          metadata,
          runtime.options.captureContent === false ? undefined : messages.flat().map(message),
        ),
      );
    },
    handleLLMStart(
      _llm: unknown,
      prompts: string[],
      id: string,
      pid?: string,
      extra?: Data,
      _tags?: string[],
      metadata?: Data,
    ) {
      observe(() => model(id, pid, extra, metadata, prompts));
    },
    handleLLMNewToken(token: string, _idx: unknown, id: string) {
      observe(() => {
        if (token) runs.get(id)?.output(token, true);
      });
    },
    handleLLMEnd(output: Result, id: string) {
      observe(() => {
        const generations = Array.isArray(output?.generations) ? output.generations : [];
        const generation = generations[0]?.[0];
        const m = generation?.message;
        const u = m?.usage_metadata;
        const usage = output?.llmOutput?.tokenUsage as Data | undefined;
        const details = usage?.promptTokensDetails as Data | undefined;
        const meta = m?.response_metadata;
        end(id, {
          model: meta?.model_name ?? output?.llmOutput?.modelName,
          id: meta?.id,
          usage: {
            input_tokens: u?.input_tokens ?? usage?.promptTokens,
            output_tokens: u?.output_tokens ?? usage?.completionTokens,
            cache_read_input_tokens: u?.input_token_details?.cache_read ?? details?.cachedTokens,
            cache_creation_input_tokens:
              u?.input_token_details?.cache_creation ?? details?.cacheCreationTokens,
            completion_tokens_details: { reasoning_tokens: u?.output_token_details?.reasoning },
          },
          choices: generations.flat().map((g) => ({
            finish_reason: g.generationInfo?.finish_reason ?? g.message?.response_metadata?.finish_reason,
            message: g.message ? message(g.message) : { content: g.text },
          })),
        });
      });
    },
    handleLLMError(error: unknown, id: string) {
      fail(error, id);
    },
    handleToolStart(
      tool: { id?: string[] },
      input: string,
      id: string,
      pid?: string,
      _tags?: string[],
      _metadata?: Data,
      runName?: string,
      toolCallId?: string,
    ) {
      observe(() => {
        // CallbackManager serializes structured tool inputs before dispatch.
        let args: unknown = input;
        if (runtime.options.captureContent !== false && typeof input === 'string' && /^\s*[\[{]/.test(input))
          observe(() => {
            args = JSON.parse(input);
          });
        save(
          id,
          start('execute_tool', { name: runName ?? tool?.id?.at(-1), toolCallId }, [args], parent(pid)?.ctx),
        );
      });
    },
    handleToolEnd(output: unknown, id: string) {
      let result: unknown;
      observe(() => {
        const msg = output as Message | null;
        const type =
          typeof msg?.getType === 'function'
            ? msg.getType()
            : typeof msg?._getType === 'function'
              ? msg._getType()
              : undefined;
        result = type === 'tool' ? msg?.content : output;
      });
      observe(() => end(id, result));
    },
    handleToolError(error: unknown, id: string) {
      fail(error, id);
    },
  };
}
