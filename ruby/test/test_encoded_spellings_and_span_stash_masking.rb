# frozen_string_literal: true
require 'securerandom'
require_relative 'test_helper'
require_relative '../lib/traceai/auto/agent'
require_relative '../lib/traceai/auto/privacy'
require_relative '../lib/traceai/auto/export'
require_relative '../lib/traceai/auto/media_admission'

class EncodedSpellingsAndSpanStashMaskingTest < Minitest::Test
  A = TraceAI::Auto

  def with_isolated_agent_config(overrides = {})
    prev_cfg = A.instance_variable_get(:@config)
    A.instance_variable_set(:@config, A::Config.new(overrides, env: {}))
    yield
  ensure
    A.instance_variable_set(:@config, prev_cfg)
  end

  def test_encoded_spellings_are_masked_across_span_attributes_events_links_and_name
    secret = "ENCODED-SPEC-SECRET-#{SecureRandom.hex(4)}"
    A.register_secret(secret)
    escaped_u = "\\u0045NCODED-SPEC-SECRET-#{secret.split('-').last}"
    pct_url = "https://user:#{secret}@example.invalid/v1?api_key=#{secret}&model=gpt-4o"

    OpenTelemetry::SDK::Trace::Span.prepend(A::MediaAdmission) unless OpenTelemetry::SDK::Trace::Span.ancestors.include?(A::MediaAdmission)
    A::MediaAdmission.verify!
    mem = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
    tp = OpenTelemetry::SDK::Trace::TracerProvider.new(resource: OpenTelemetry::SDK::Resources::Resource.create('service.name' => 'svc'))
    tp.add_span_processor(A::CoveredAncestry.new)
    tp.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(mem))

    link_ctx = OpenTelemetry::Trace::SpanContext.new(
      trace_id: OpenTelemetry::Trace.generate_trace_id,
      span_id: OpenTelemetry::Trace.generate_span_id,
      trace_flags: OpenTelemetry::Trace::TraceFlags::SAMPLED,
      tracestate: OpenTelemetry::Trace::Tracestate.from_string("vendor=#{escaped_u}")
    )
    span = tp.tracer('traceai-auto').start_span(
      "chat #{escaped_u}",
      links: [OpenTelemetry::Trace::Link.new(link_ctx, {'link.attr' => escaped_u, 'link.url' => pct_url})],
      attributes: {
        'gen_ai.span.kind' => 'LLM',
        'input.value' => "{\"prompt\":\"see #{escaped_u}\",\"url\":\"#{pct_url}\"}",
        'custom.escaped' => "before #{escaped_u} after"
      }
    )
    span.add_event('evt', attributes: {'evt.msg' => "fail #{escaped_u}", 'evt.url' => pct_url})
    span.finish

    with_isolated_agent_config do
      exported = []
      app_exp = Object.new
      app_exp.define_singleton_method(:export) { |spans, timeout: nil| exported.concat(spans); 0 }
      exporter = A::ResourceExporter.new(app_exp, A::ExportResource.new({}), sdk_records: true)
      assert_equal 0, exporter.export([mem.finished_spans.last])
      out = exported.last
      wire_text = [
        out.name,
        out.attributes.to_s,
        out.events.map { |e| [e.name, e.attributes] }.to_s,
        out.links.map { |l| [l.span_context.tracestate.to_h, l.attributes] }.to_s
      ].join("\n")
      refute_includes wire_text, secret
      refute_includes wire_text, escaped_u
      refute_includes wire_text, "user:#{secret}"
    end
  end

  def test_span_internal_stash_media_shadow_never_exposes_raw_secrets_or_mutates_app_span_data
    secret = "STASH-SPAN-SECRET-#{SecureRandom.hex(4)}"
    A.register_secret(secret)
    OpenTelemetry::SDK::Trace::Span.prepend(A::MediaAdmission) unless OpenTelemetry::SDK::Trace::Span.ancestors.include?(A::MediaAdmission)
    A::MediaAdmission.verify!

    mem = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
    tp = OpenTelemetry::SDK::Trace::TracerProvider.new(resource: OpenTelemetry::SDK::Resources::Resource.create('service.name' => 'svc'))
    tp.add_span_processor(A::CoveredAncestry.new)
    tp.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(mem))

    span = tp.tracer('traceai-auto').start_span('chat', attributes: {
      'gen_ai.span.kind' => 'LLM',
      'input.value' => "secret=#{secret}",
      'output.value' => 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2Z0AAAAASUVORK5CYII='
    })
    span.set_attribute('extra.secret', secret)
    span.finish

    raw = mem.finished_spans.last
    refute_nil span.instance_variable_get(:@traceai_attribute_media)

    with_isolated_agent_config do
      exported = []
      app_exp = Object.new
      app_exp.define_singleton_method(:export) { |spans, timeout: nil| exported.concat(spans); 0 }
      exporter = A::ResourceExporter.new(app_exp, A::ExportResource.new({}), sdk_records: true)
      assert_equal 0, exporter.export([raw])
      out = exported.last
      refute_includes out.attributes.to_s, secret
      assert_equal "secret=#{secret}", raw.attributes['input.value'], 'original app SpanData stays unmutated'
      proto = Opentelemetry::Proto::Collector::Trace::V1::ExportTraceServiceRequest.decode(A::Protobuf.encode([A::Privacy.snapshot(raw, A::ExportResource.new({}), A.config)]))
      refute_includes proto.to_json, secret
    end
  end
end
