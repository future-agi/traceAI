# frozen_string_literal: true
require_relative 'test_helper'
require_relative '../lib/traceai/auto/agent'
require_relative '../lib/traceai/auto/privacy'
require_relative '../lib/traceai/auto/export'

class ZipkinFallbackAndSentryDscMaskingTest < Minitest::Test
  A = TraceAI::Auto

  # Simulated Zipkin-style application exporter reading span_data.resource.attribute_enumerator,
  # span_data.name, span_data.attributes, span_data.events, and span_data.status.
  class ZipkinLikeExporter
    attr_reader :exported
    def initialize
      @exported = []
    end
    def export(spans, timeout: nil)
      spans.each do |sd|
        @exported << {
          name: sd.name,
          status_desc: sd.status.description,
          resource: sd.resource.attribute_enumerator.to_h,
          attributes: sd.attributes,
          tracestate: sd.tracestate.to_h,
          events: sd.events.map { |e| [e.name, e.attributes] }
        }
      end
      0
    end
    def force_flush(timeout: nil) = 0
    def shutdown(timeout: nil) = 0
  end

  def with_isolated_agent_config(overrides = {})
    prev_cfg = A.instance_variable_get(:@config)
    A.instance_variable_set(:@config, A::Config.new(overrides, env: {}))
    yield
  ensure
    A.instance_variable_set(:@config, prev_cfg)
  end

  def test_zipkin_fallback_exporter_receives_scrubbed_resource_and_agent_spans
    secret = "ZPK-FALLBACK-SECRET-#{SecureRandom.hex(6)}"
    A.register_secret(secret)

    app_resource = OpenTelemetry::SDK::Resources::Resource.create(
      'service.name' => "zipkin-app-#{secret}",
      'deployment.environment' => "prod-#{secret}"
    )
    tp = OpenTelemetry::SDK::Trace::TracerProvider.new(resource: app_resource)
    mem = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
    zipkin = ZipkinLikeExporter.new

    with_isolated_agent_config do
      exporter = A::ResourceExporter.new(zipkin, A::ExportResource.new({'project_name' => 'zipkin-check'}), sdk_records: true)
      tp.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(mem))

      # Agent-owned AI span exported through ResourceExporter -> zipkin
      ai_span = tp.tracer('traceai-auto').start_span("chat #{secret}", attributes: {
        'gen_ai.span.kind' => 'LLM',
        'input.value' => "prompt with #{secret}"
      })
      ai_span.status = OpenTelemetry::Trace::Status.error("upstream #{secret}")
      ai_span.finish

      raw_sd = mem.finished_spans.last
      assert_equal 0, exporter.export([raw_sd])
      got = zipkin.exported.last
      refute_includes got[:name], secret
      refute_includes got[:status_desc], secret
      refute_includes got[:resource]['service.name'], secret
      refute_includes got[:resource]['deployment.environment'], secret
      refute_includes got[:attributes]['input.value'], secret
      assert_equal 'zipkin-check', got[:resource]['project_name']
    end
  end

  def test_sentry_dsc_tracestate_and_baggage_are_masked_on_agent_spans_while_unrelated_app_spans_stay_intact
    secret = "SENTRY-DSC-SECRET-#{SecureRandom.hex(6)}"
    A.register_secret(secret)

    # Separate application-only processor + Zipkin-style exporter NOT registered with TraceAI::Auto:
    # Per ruby/README.md, unrelated non-AI application spans on app exporters stay untouched.
    app_exported = []
    app_only_exp = Object.new
    app_only_exp.define_singleton_method(:export) { |spans, timeout: nil| app_exported.concat(spans); 0 }
    app_only_exp.define_singleton_method(:force_flush) { |timeout: nil| 0 }
    app_only_exp.define_singleton_method(:shutdown) { |timeout: nil| 0 }

    app_tp = OpenTelemetry::SDK::Trace::TracerProvider.new(
      resource: OpenTelemetry::SDK::Resources::Resource.create('service.name' => 'app-worker')
    )
    app_tp.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(app_only_exp))
    unrelated = app_tp.tracer('app').start_span('http.request', attributes: {'app.note' => 'keep-me'})
    unrelated.finish
    assert_equal 'keep-me', app_exported.last.attributes['app.note']

    # Now verify Sentry DSC in tracestate + baggage carrier on an agent-owned AI span exported via ResourceExporter
    dsc_state = OpenTelemetry::Trace::Tracestate.from_string("sentry=public_key-#{secret},fi=r:1")
    parent_ctx = OpenTelemetry::Trace.context_with_span(
      OpenTelemetry::Trace.non_recording_span(
        OpenTelemetry::Trace::SpanContext.new(
          trace_id: OpenTelemetry::Trace.generate_trace_id,
          span_id: OpenTelemetry::Trace.generate_span_id,
          trace_flags: OpenTelemetry::Trace::TraceFlags::SAMPLED,
          tracestate: dsc_state,
          remote: true
        )
      )
    )
    baggage_ctx = OpenTelemetry::Baggage.set_value('sentry-public_key', secret, context: parent_ctx)

    zipkin = ZipkinLikeExporter.new
    with_isolated_agent_config do
      mem = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
      tp = OpenTelemetry::SDK::Trace::TracerProvider.new(resource: OpenTelemetry::SDK::Resources::Resource.create('service.name' => 'svc'))
      tp.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(mem))

      span = tp.tracer('traceai-auto').start_span('openai.chat', with_parent: baggage_ctx, attributes: {
        'gen_ai.span.kind' => 'LLM',
        'traceai.capture.layer' => 'wire',
        'sentry.baggage' => "sentry-trace_id=abc,sentry-public_key=#{OpenTelemetry::Baggage.value('sentry-public_key', context: baggage_ctx)}"
      })
      span.finish

      exporter = A::ResourceExporter.new(zipkin, A::ExportResource.new({}), sdk_records: true)
      assert_equal 0, exporter.export([mem.finished_spans.last])
      got = zipkin.exported.last
      refute_includes got[:tracestate]['sentry'].to_s, secret
      refute_includes got[:attributes]['sentry.baggage'].to_s, secret
      assert_equal 'r:1', got[:tracestate]['fi']
    end
  end
end
