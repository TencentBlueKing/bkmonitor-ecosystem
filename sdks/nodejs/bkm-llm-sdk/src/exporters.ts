// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import {
  OTLPExporterBase,
  getSharedConfigurationDefaults,
  mergeOtlpSharedConfigurationWithDefaults,
} from "@opentelemetry/otlp-exporter-base";
import {
  createOtlpHttpExportDelegate,
  getSharedConfigurationFromEnvironment,
  httpAgentFactoryFromOptions,
} from "@opentelemetry/otlp-exporter-base/node-http";
import type { ISerializer } from "@opentelemetry/otlp-transformer";
import {
  ProtobufLogsSerializer,
  ProtobufMetricsSerializer,
  ProtobufTraceSerializer,
} from "@opentelemetry/otlp-transformer";

export interface Connection {
  endpoint?: string;
  apiKey?: string;
  headers?: Record<string, string> | string;
}

function parseEndpointUrl(raw: string): URL {
  const url = new URL(raw.includes("://") ? raw : "http://" + raw);
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password)
    throw new TypeError("Invalid OTLP endpoint");
  return url;
}

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

// Use OTel serializers with explicit headers only. Environment headers must never
// travel to a collector selected by the application.
/** @internal */
export function exporters({ endpoint, apiKey, headers }: Connection) {
  const explicitEndpoint = endpoint?.trim();
  const envBase = process.env.OTEL_EXPORTER_OTLP_ENDPOINT?.trim();
  const base = explicitEndpoint || envBase || "http://localhost:4318";
  const baseUrl = parseEndpointUrl(base);
  const basePrefix = baseUrl.pathname.replace(/\/+$/, "").replace(/\/v1\/(traces|metrics|logs)$/, "");
  const auth = new Headers(typeof headers === "string" ? undefined : headers);
  if (typeof headers === "string" && headers.trim()) {
    for (const entry of headers.split(",")) {
      const trimmed = entry.trim();
      if (!trimmed) continue;
      const separator = trimmed.indexOf("=");
      if (separator <= 0) throw new TypeError("Expected headers in key=value format");
      const key = trimmed.slice(0, separator).trim();
      if (!key) throw new TypeError("Expected headers in key=value format");
      auth.set(key, safeDecode(trimmed.slice(separator + 1).trim()));
    }
  }
  if (apiKey?.trim() && !auth.has("x-bk-token")) auth.set("x-bk-token", apiKey.trim());
  auth.set("content-type", "application/x-protobuf");
  function create<T, R>(signal: string, serializer: ISerializer<T, R>) {
    const signalEnv = explicitEndpoint
      ? undefined
      : process.env[`OTEL_EXPORTER_OTLP_${signal.toUpperCase()}_ENDPOINT`]?.trim();
    const target = signalEnv ? parseEndpointUrl(signalEnv) : new URL(baseUrl);
    if (!signalEnv) target.pathname = basePrefix + "/v1/" + signal;
    return new OTLPExporterBase(
      createOtlpHttpExportDelegate(
        {
          ...mergeOtlpSharedConfigurationWithDefaults(
            {},
            getSharedConfigurationFromEnvironment(signal.toUpperCase()),
            getSharedConfigurationDefaults(),
          ),
          url: target.href,
          headers: async () => Object.fromEntries(auth),
          agentFactory: httpAgentFactoryFromOptions({ keepAlive: true }),
        },
        serializer,
      ),
    );
  }
  return {
    traces: create("traces", ProtobufTraceSerializer),
    metrics: create("metrics", ProtobufMetricsSerializer),
    logs: create("logs", ProtobufLogsSerializer),
  };
}
