// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { begin, type Operation } from './telemetry';
import { context, createContextKey, trace, type Context, type Span } from '@opentelemetry/api';
import { runtime, contextAttributes, withAgentName, traceContext, type TraceContext } from './context';
import { observe, ResponseCollector } from './messages';

export interface SpanOptions extends TraceContext {
  name?: string;
  description?: string;
  model?: string;
  provider?: string;
  toolCallId?: string;
  toolType?: 'function' | 'extension' | 'datastore';
  agentId?: string;
}
// The client owns all request/response objects. Only project known fields;
// SDK transport options can contain credentials and raw HTTP responses.
/** @internal */
export interface Adapter {
  request: (value: any) => unknown;
  response: (value: any, stream: boolean) => unknown;
}

type Fn = (...args: any[]) => any;
const modelCall = createContextKey('bkm-llm-sdk.model');
/** @internal */
export class Invocation {
  private ended = false;
  constructor(
    private span: Span,
    readonly ctx: Context,
    private collector: ResponseCollector,
    private finish: (errorType?: string) => void,
    private adapter?: Adapter,
  ) {}
  input(value: unknown) {
    observe(() => this.collector.input([value]));
  }
  firstOutput(firstMs?: number) {
    this.collector.firstOutput(firstMs);
  }
  output(value: unknown, stream = false) {
    observe(() => this.collector.accept(this.adapter ? this.adapter.response(value, stream) : value, stream));
  }
  end(result?: unknown, errorType?: string) {
    if (this.ended) return;
    this.ended = true;
    if (result !== undefined) this.output(result);
    observe(() => this.collector.finish(errorType));
    try {
      this.finish(errorType);
    } catch {
      this.span.end();
    }
  }
  private fail(error: unknown): never {
    this.end(undefined, error instanceof Error ? (error.constructor?.name ?? 'Error') : 'Error');
    throw error;
  }
  private step(
    iterator: Iterator<unknown> | AsyncIterator<unknown>,
    key: 'next' | 'return' | 'throw',
    args: unknown[],
  ) {
    const complete = (item: IteratorResult<unknown>) => {
      if (item.done) this.end();
      else this.output(item.value, true);
      return item;
    };
    try {
      const result = context.with(this.ctx, () => Reflect.apply(iterator[key]!, iterator, args));
      return result instanceof Promise
        ? result.then(complete, (error) => this.fail(error))
        : complete(result);
    } catch (error) {
      return this.fail(error);
    }
  }
  private iterator(source: Iterator<unknown> | AsyncIterator<unknown>) {
    return new Proxy(source, {
      get: (obj, key, proxy) => {
        const member = Reflect.get(obj, key, obj);
        if (typeof member !== 'function') return member;
        if (key === Symbol.asyncIterator || key === Symbol.iterator) return () => proxy;
        if (key === 'next' || key === 'throw' || key === 'return')
          return (...args: unknown[]) => this.step(obj, key, args);
        return member.bind(obj);
      },
    });
  }
  private result(value: any) {
    try {
      return this.trackResult(value);
    } catch {
      this.end();
      return value;
    }
  }
  private trackResult(value: any) {
    if (typeof value?.next === 'function' && (value[Symbol.iterator] || value[Symbol.asyncIterator]))
      return this.iterator(value);
    if (typeof value?.[Symbol.asyncIterator] === 'function') {
      // OpenAI uses the same iterator factory for for-await, tee() and toReadableStream().
      // Wrap it once so consuming both branches of a tee records each chunk only once.
      const factory = Object.getOwnPropertyDescriptor(value, 'iterator');
      if (
        factory?.writable &&
        typeof factory.value === 'function' &&
        typeof value.tee === 'function' &&
        typeof value.toReadableStream === 'function'
      ) {
        value.iterator = (...args: unknown[]) => this.iterator(factory.value.apply(value, args));
        return value;
      }
      return new Proxy(value, {
        get: (obj, key) => {
          const member = Reflect.get(obj, key, obj);
          if (key === Symbol.asyncIterator) return () => this.iterator(member.call(obj));
          return typeof member === 'function' ? member.bind(obj) : member;
        },
      });
    }
    this.end(value);
    return value;
  }
  run(fn: Fn, receiver: unknown, args: unknown[]) {
    let value;
    try {
      value = context.with(this.ctx, () => fn.apply(receiver, args));
    } catch (error) {
      return this.fail(error);
    }
    // Instrumentation failures after the call must preserve the original result.
    try {
      if (typeof value?.then !== 'function') return this.result(value);
      const follow = (promise: Promise<unknown>) =>
        promise.then(
          (data) => this.result(data),
          (err) => this.fail(err),
        );
      // APIPromise parses lazily. Calling then here would consume asResponse() bodies.
      if (typeof value.parse === 'function' && typeof value.asResponse === 'function') {
        const parse = value.parse.bind(value),
          raw = value.asResponse.bind(value);
        let parsed: Promise<unknown> | undefined;
        value.parse = () => (parsed ??= follow(parse()));
        value.asResponse = () =>
          raw().then(
            (res: unknown) => {
              if (!parsed) this.end();
              return res;
            },
            (err: unknown) => this.fail(err),
          );
        return value;
      }
      return follow(value);
    } catch {
      this.end();
      return value;
    }
  }
}

function operationAttributes(
  operation: Operation,
  options: SpanOptions,
  name: string,
  model: string | undefined,
  parent: Context,
) {
  const attrs = contextAttributes(parent);
  attrs['gen_ai.operation.name'] = operation;
  if (model) attrs['gen_ai.request.model'] = model;
  if (options.provider) attrs['gen_ai.provider.name'] = options.provider;
  if (operation === 'invoke_agent') {
    attrs['gen_ai.agent.name'] = name;
    if (options.agentId) attrs['gen_ai.agent.id'] = options.agentId;
    if (options.description) attrs['gen_ai.agent.description'] = options.description;
  }
  if (operation === 'invoke_workflow') attrs['gen_ai.workflow.name'] = name;
  if (operation === 'execute_tool') {
    attrs['gen_ai.tool.name'] = name;
    attrs['gen_ai.tool.type'] = options.toolType ?? 'function';
    if (options.description) attrs['gen_ai.tool.description'] = options.description;
  }
  return attrs;
}

/** @internal */
export function start(
  operation: Operation,
  options: SpanOptions,
  args: unknown[] = [],
  parent = context.active(),
  adapter?: Adapter,
) {
  const tracer = runtime.tracer;
  if (!tracer || !runtime.handler) return;
  const name = options.name || operation;
  const modelOp = operation === 'chat' || operation === 'embeddings';
  const first = args[0] as { model?: unknown } | undefined;
  let model = options.model;
  if (modelOp && !model)
    observe(() => {
      if (typeof first?.model === 'string') model = first.model;
    });

  const attrs = operationAttributes(operation, options, name, modelOp ? model : undefined, parent);
  const recording = begin(runtime.handler, tracer, operation, { ...options, model }, parent);
  const { span } = recording;
  span.setAttributes(attrs);
  let ctx = recording.context ?? trace.setSpan(parent, span);
  if (operation === 'invoke_agent') ctx = withAgentName(ctx, name);
  if (modelOp) ctx = ctx.setValue(modelCall, true);
  const collector = new ResponseCollector(span, operation, runtime.options, recording.model);
  observe(() => collector.input(adapter ? [adapter.request(first)] : args));
  if (options.toolCallId) span.setAttribute('gen_ai.tool.call.id', options.toolCallId);
  return new Invocation(span, ctx, collector, recording.finish, adapter);
}

/** @internal */
export function wrap<F extends Fn>(
  operation: Operation,
  fn: F,
  options: SpanOptions,
  automatic = false,
  adapter?: Adapter,
): F {
  const name = options.name || fn.name || operation;
  return function (this: unknown, ...args: unknown[]) {
    const tracer = runtime.tracer;
    if (!tracer || (automatic && context.active().getValue(modelCall))) return fn.apply(this, args);
    const invoke = () => {
      let invocation: Invocation | undefined;
      observe(() => {
        invocation = start(operation, { ...options, name }, args, context.active(), adapter);
      });

      return invocation ? invocation.run(fn, this, args) : fn.apply(this, args);
    };
    return options.sessionId != null || options.userId != null || options.attributes
      ? traceContext(options, invoke)
      : invoke();
  } as F;
}
// Only require the standard method metadata we use, so wrapper callers need no decorator types.
type MethodContext = { kind: 'method'; name: string | symbol };
type Wrapper = <F extends Fn>(fn: F, context?: MethodContext) => F;

function decorator(operation: Operation) {
  function apply<F extends Fn>(fn: F, options: SpanOptions, ctx?: MethodContext): F {
    if (ctx?.kind === 'method' && !options.name) options = { ...options, name: String(ctx.name) };
    return wrap(operation, fn, options);
  }
  function decorate<F extends Fn>(fn: F, context?: MethodContext): F;
  function decorate(options?: SpanOptions): Wrapper;
  function decorate(arg: Fn | SpanOptions = {}, ctx?: MethodContext) {
    if (typeof arg === 'function') return apply(arg, {}, ctx);
    return <F extends Fn>(fn: F, context?: MethodContext) => apply(fn, arg, context);
  }
  return decorate;
}
export const agent = decorator('invoke_agent');
export const llm = decorator('chat');
export const embedding = decorator('embeddings');
export const tool = decorator('execute_tool');
export const chain = decorator('invoke_workflow');
export const task = decorator('task');
