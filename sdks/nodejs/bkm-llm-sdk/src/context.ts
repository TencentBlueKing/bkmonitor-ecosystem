// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import type {
  ExtendedTelemetryHandler,
  InvocationMetricsRecorder,
} from "@loongsuite/opentelemetry-util-genai";
import {
  context,
  createContextKey,
  propagation,
  type Attributes,
  type Context,
  type Tracer,
} from "@opentelemetry/api";
import { NoopSpanProcessor, type Span } from "@opentelemetry/sdk-trace";
import { normalizeAttributes, type TraceExporterConfig } from "./normalizer";

/** @internal */
export const runtime: {
  tracer?: Tracer;
  handler?: ExtendedTelemetryHandler;
  embeddingMetrics?: InvocationMetricsRecorder;
  options: TraceExporterConfig;
} = { options: {} };
export interface TraceContext {
  sessionId?: string | number;
  userId?: string | number;
  attributes?: Attributes;
  asBaggage?: boolean;
}
const local = createContextKey("bkm-llm-sdk.attributes");
const conversation = "gen_ai.conversation.id";
const session = "gen_ai.session.id";

/** @internal */
export function identity({ sessionId, userId }: TraceContext) {
  const attrs: Record<string, string> = {};
  if (sessionId != null && String(sessionId).trim()) attrs[conversation] = String(sessionId).trim();
  if (userId != null && String(userId).trim()) attrs["user.id"] = String(userId).trim();
  return attrs;
}

/** @internal */
export function withAgentName(ctx: Context, name: string) {
  return ctx.setValue(local, { ...(ctx.getValue(local) as Attributes), "gen_ai.agent.name": name });
}

export function traceContext<T>(options: TraceContext, fn: () => T): T {
  let ctx = context.active();
  const ids = identity(options);
  const attrs = { ...(ctx.getValue(local) as Attributes), ...options.attributes, ...ids };
  ctx = ctx.setValue(local, attrs);
  let baggage = propagation.getBaggage(ctx) ?? propagation.createBaggage();
  if (ids[conversation]) ids[session] = ids[conversation];
  for (const [key, value] of Object.entries(ids)) {
    baggage = options.asBaggage === false ? baggage.removeEntry(key) : baggage.setEntry(key, { value });
  }
  return context.with(propagation.setBaggage(ctx, baggage), fn);
}

/** @internal */
export function contextAttributes(ctx: Context) {
  const baggage = propagation.getBaggage(ctx);
  const inherited = identity({
    sessionId: baggage?.getEntry(conversation)?.value ?? baggage?.getEntry(session)?.value,
    userId: baggage?.getEntry("user.id")?.value,
  });
  return normalizeAttributes({ ...inherited, ...(ctx.getValue(local) as Attributes) }, runtime.options);
}
/** @internal */
export class ContextProcessor extends NoopSpanProcessor {
  override onStart(span: Span, parent: Context) {
    span.setAttributes(contextAttributes(parent));
  }
}
