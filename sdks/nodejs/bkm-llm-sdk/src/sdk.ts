// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { ExtendedTelemetryHandler, InvocationMetricsRecorder } from '@loongsuite/opentelemetry-util-genai';
import { createNoopMeter, context, metrics, trace, propagation, diag } from '@opentelemetry/api';
import { logs } from '@opentelemetry/api-logs';
import { AsyncLocalStorageContextManager } from '@opentelemetry/context-async-hooks';
import { CompositePropagator, W3CBaggagePropagator, W3CTraceContextPropagator } from '@opentelemetry/core';
import {
  type Resource,
  resourceFromAttributes,
  defaultResource,
  detectResources,
  envDetector,
} from '@opentelemetry/resources';
import { TracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace';
import { LoggerProvider, BatchLogRecordProcessor } from '@opentelemetry/sdk-logs';
import { MeterProvider, PeriodicExportingMetricReader } from '@opentelemetry/sdk-metrics';
import { BkGenAiSpanExporter, type TraceExporterConfig } from './normalizer';
import { exporters, type Connection } from './exporters';
import { ContextProcessor, runtime } from './context';
import { installOpenAI } from './integrations/clients';

export interface SignalConfig {
  enabled?: boolean;
}
export interface TracesConfig extends SignalConfig {
  exporter?: TraceExporterConfig;
}
export interface InitOptions extends Connection {
  serviceName?: string;
  enabled?: boolean;
  traces?: TracesConfig;
  logs?: SignalConfig;
  metrics?: SignalConfig;
  instrumentations?: { openai?: boolean };
}
type Provider = TracerProvider | MeterProvider | LoggerProvider;
const providers: Provider[] = [];
const cleanup: Array<() => void> = [];
let initialized = false;

const signalKeys = ['enabled'];
const sections = {
  traces: [...signalKeys, 'exporter'],
  logs: signalKeys,
  metrics: signalKeys,
  instrumentations: ['openai'],
};
const sectionNames = Object.keys(sections) as (keyof typeof sections)[];
const initKeys = ['serviceName', 'endpoint', 'apiKey', 'headers', 'enabled', ...sectionNames];

function warnUnknownKeys(section: string, obj: object | undefined, allowed: string[]) {
  if (!obj) return;
  const unknown = Object.keys(obj).filter((k) => !allowed.includes(k));
  if (unknown.length) diag.warn(`Unknown key(s) in ${section} config ignored: ${unknown.join(', ')}`);
}

function enabled(value?: boolean) {
  if (value !== undefined && typeof value !== 'boolean') throw new TypeError('Expected boolean flag');
  return value !== false;
}
function onExit() {
  void shutdown().catch((error) => diag.error('SDK shutdown failed', error));
}

function validateSections(config: InitOptions) {
  for (const group of [...sectionNames.map((name) => config[name]), config.traces?.exporter]) {
    if (group !== undefined && (!group || typeof group !== 'object' || Array.isArray(group)))
      throw new TypeError('Expected configuration object');
  }
}

function traceOptions(config: InitOptions) {
  for (const group of [config, config.traces]) {
    if (group && ('captureContent' in group || 'capture_content' in group))
      throw new TypeError('Use traces.exporter.captureContent');
  }
  warnUnknownKeys('init', config, initKeys);
  for (const name of sectionNames) warnUnknownKeys(name, config[name], sections[name]);
  const options = { ...config.traces?.exporter };
  for (const key of Object.keys(options)) {
    if (!['captureContent', 'maxContentLength', 'maxExportBatchSize'].includes(key))
      throw new TypeError('Unknown traces.exporter option: ' + key);
  }
  enabled(options.captureContent);
  const auto = enabled(config.instrumentations?.openai);
  for (const n of [options.maxContentLength, options.maxExportBatchSize]) {
    if (n !== undefined && (!Number.isSafeInteger(n) || n < 1))
      throw new RangeError('Expected a positive integer');
  }
  return { options, auto };
}

type Outputs = ReturnType<typeof exporters>;

function initTracing(
  config: InitOptions,
  options: TraceExporterConfig,
  exporter: Outputs['traces'],
  resource: Resource,
) {
  const manager = new AsyncLocalStorageContextManager();
  if (context.setGlobalContextManager(manager)) {
    manager.enable();
    cleanup.push(() => context.disable());
  }
  if (
    propagation.setGlobalPropagator(
      new CompositePropagator({
        propagators: [new W3CTraceContextPropagator(), new W3CBaggagePropagator()],
      }),
    )
  )
    cleanup.push(() => propagation.disable());
  const batch = new BatchSpanProcessor({
    exporter: new BkGenAiSpanExporter(exporter, options),
    maxExportBatchSize: options.maxExportBatchSize,
    maxQueueSize: Math.max(2048, options.maxExportBatchSize ?? 0),
  });
  const provider = new TracerProvider({ resource, spanProcessors: [new ContextProcessor(), batch] });
  const owned = trace.setGlobalTracerProvider(provider);
  if (owned) {
    const registered = trace.getTracerProvider();
    cleanup.push(() => {
      if (trace.getTracerProvider() === registered) trace.disable();
    });
  }
  // OTel JS 2.x providers have immutable processor lists.
  if (owned || config.endpoint || config.apiKey || config.headers) {
    providers.push(provider);
    runtime.tracer = provider.getTracer('bkm-llm-sdk');
  } else {
    void provider.shutdown();
    runtime.tracer = trace.getTracer('bkm-llm-sdk');
  }
  runtime.options = options;
}

function initLogs(exporter: Outputs['logs'], resource: Resource) {
  const provider = new LoggerProvider({
    resource,
    processors: [new BatchLogRecordProcessor({ exporter })],
  });
  if (logs.setGlobalLoggerProvider(provider) === provider) {
    providers.push(provider);
    cleanup.push(() => {
      if (logs.getLoggerProvider() === provider) logs.disable();
    });
  } else void provider.shutdown();
}

function initMetrics(exporter: Outputs['metrics'], resource: Resource) {
  const provider = new MeterProvider({
    resource,
    readers: [new PeriodicExportingMetricReader({ exporter })],
  });
  if (metrics.setGlobalMeterProvider(provider)) {
    providers.push(provider);
    cleanup.push(() => {
      if (metrics.getMeterProvider() === provider) metrics.disable();
    });
  } else void provider.shutdown();
}

export function init(config: InitOptions = {}): string[] {
  if (initialized || !enabled(config.enabled)) return [];
  validateSections(config);
  const tracesOn = enabled(config.traces?.enabled),
    logsOn = enabled(config.logs?.enabled),
    metricsOn = enabled(config.metrics?.enabled);
  if (!tracesOn && !logsOn && !metricsOn) return [];
  const { options, auto } = traceOptions(config);
  const output = exporters(config);
  const env = detectResources({ detectors: [envDetector] });
  const name =
    config.serviceName?.trim() ||
    String(env.attributes['service.name'] ?? '').trim() ||
    'bkmonitor-llm-agent';
  const resource = defaultResource()
    .merge(env)
    .merge(resourceFromAttributes({ 'service.name': name }));
  const active: string[] = [];
  initialized = true;
  try {
    if (tracesOn) {
      initTracing(config, options, output.traces, resource);
      if (auto && installOpenAI(cleanup)) active.push('openai');
    }
    if (logsOn) initLogs(output.logs, resource);
    if (metricsOn) initMetrics(output.metrics, resource);
    const tracer = runtime.tracer;
    if (tracer) {
      const meter = metricsOn ? metrics.getMeter('bkm-llm-sdk') : createNoopMeter();
      runtime.handler = new ExtendedTelemetryHandler({
        tracerProvider: { getTracer: () => tracer },
        meterProvider: { getMeter: () => meter },
      });
      if (metricsOn) runtime.embeddingMetrics = new InvocationMetricsRecorder(meter);
    }
    process.once('beforeExit', onExit);
    return active;
  } catch (error) {
    onExit();
    diag.warn('Failed to initialize OTel providers (failing open)', error);
    return [];
  }
}

export async function forceFlush(timeoutMillis = 30000): Promise<boolean> {
  let timer: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([
      Promise.all(providers.map((p) => p.forceFlush())).then(() => true),
      new Promise<boolean>((resolve) => {
        timer = setTimeout(() => resolve(false), timeoutMillis);
      }),
    ]);
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}
export async function shutdown() {
  process.removeListener('beforeExit', onExit);
  initialized = false;
  runtime.tracer = undefined;
  runtime.handler = undefined;
  runtime.embeddingMetrics = undefined;
  runtime.options = {};
  for (const undo of cleanup.splice(0).reverse()) undo();
  await Promise.all(providers.splice(0).map((p) => p.shutdown()));
}
