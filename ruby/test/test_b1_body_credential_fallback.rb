# frozen_string_literal: true
require 'securerandom'
require 'stringio'
require_relative 'test_helper'
require_relative '../lib/traceai/auto/agent'
require_relative '../lib/traceai/auto/export'
require_relative '../lib/traceai/auto/privacy'
require_relative '../lib/traceai/auto/wire'
require_relative '../lib/traceai/auto/transports'

class B1BodyCredentialFallbackTest < Minitest::Test
  A = TraceAI::Auto

  def test_wire_build_learns_credentials_from_oversized_request_body_before_discarding
    s_known = "B1-OVERLIMIT-KNOWN-#{SecureRandom.hex(6)}"
    body_k = JSON.generate(model: 'gpt-4o-mini', api_key: s_known, messages: [{role: 'user', content: 'x' * 2048}])
    req_k = {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'}, body: body_k}
    resp = {status: 200, headers: {'content-type' => 'application/json'}, body: '{"id":"ok"}', size: 11}
    result = A::Wire.build(req_k, resp, limit: 256)
    refute_nil result
    assert_equal true, result.attributes['traceai.wire.truncated']
    refute result.attributes.key?('input.value')
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_known}", A::SECRET_REGISTRY.snapshot)

    # Unknown host returns nil for truncated wire spans, yet still observes body credentials.
    s_unknown = "B1-OVERLIMIT-UNKNOWN-#{SecureRandom.hex(6)}"
    body_u = JSON.generate(model: 'gpt-4o-mini', client_secret: s_unknown, messages: [{role: 'user', content: 'x' * 2048}])
    req_u = {method: 'POST', url: 'http://127.0.0.1:1234/v1/chat/completions', headers: {'content-type' => 'application/json'}, body: body_u}
    assert_nil A::Wire.build(req_u, resp, limit: 256)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_unknown}", A::SECRET_REGISTRY.snapshot)
  end

  def test_capture_reset_request_learns_credentials_from_oversized_body_before_dropping
    secret = "B1-CAPTURE-OVER-#{SecureRandom.hex(6)}"
    prev_cfg = A.instance_variable_get(:@config)
    A.instance_variable_set(:@config, A::Config.new({wire_max_body_bytes: 256}, env: {}))
    body = JSON.generate(model: 'gpt-4o-mini', client_secret: secret, messages: [{role: 'user', content: 'y' * 1024}])
    cap = A::Capture.new('POST', 'http://127.0.0.1:1234/v1/chat/completions', {'content-type' => 'application/json'}, body)
    assert_equal true, cap.request[:truncated]
    assert_nil cap.request[:body]
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{secret}", A::SECRET_REGISTRY.snapshot)
  ensure
    A.instance_variable_set(:@config, prev_cfg)
  end

  def test_malformed_json_form_header_and_duplicate_key_bodies_still_learn_credentials
    s_json = "B1-MALFORMED-JSON-#{SecureRandom.hex(6)}"
    s_dup = "B1-DUPLICATE-JSON-#{SecureRandom.hex(6)}"
    s_form = "B1-FORM-URLENC-#{SecureRandom.hex(6)}"
    s_auth = "B1-FORM-BEARER-#{SecureRandom.hex(6)}"
    s_hdr = "B1-PLAIN-HDR-#{SecureRandom.hex(6)}"
    s_esc = "B1-ESCAPED-JSON-#{SecureRandom.hex(6)}"
    s_arr = "B1-NESTED-ARR-#{SecureRandom.hex(6)}"
    resp = {status: 200, headers: {'content-type' => 'application/json'}, body: '{"id":"ok"}', size: 11}

    req1 = {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'},
            body: "{\"model\":\"gpt-4o\",\"api_key\":\"#{s_json}\",\"credentials\":{\"nested\":[\"#{s_arr}\"]},\"payload\":\"{\\\"client_secret\\\":\\\"#{s_esc}\\\"}\",\"messages\":[{\"content\":\"broken"}
    A::Wire.build(req1, resp, limit: 4096)

    req_dup = {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'},
               body: "{\"model\":\"gpt-4o\",\"api_key\":\"#{s_dup}\",\"api_key\":\"ok\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}]}"}
    A::Wire.build(req_dup, resp, limit: 4096)

    req2 = {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/x-www-form-urlencoded'},
            body: "grant_type=client_credentials&client_secret=#{s_form}&authorization=Bearer%20#{s_auth}"}
    A::Wire.build(req2, resp, limit: 4096)

    req3 = {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'text/plain'},
            body: "note=hello\nAuthorization: Bearer #{s_hdr}\n"}
    A::Wire.build(req3, resp, limit: 4096)

    snap = A::SECRET_REGISTRY.snapshot
    [s_json, s_dup, s_form, s_auth, s_hdr, s_esc, s_arr].each do |sec|
      assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{sec}", snap), "expected #{sec} to be learned"
    end
  end

  def test_codec_nesting_overflow_and_observe_budget_exhaustion_still_learn_credentials
    s_deep = "B1-DEEP-NEST-#{SecureRandom.hex(6)}"
    s_wide = "B1-WIDE-LIMIT-#{SecureRandom.hex(6)}"
    s_wide_obj = "B1-WIDE-OBJ-#{SecureRandom.hex(6)}"
    resp = {status: 200, headers: {'content-type' => 'application/json'}, body: '{"id":"ok"}', size: 11}

    deep_body = ('{"a":' * 72) + "{\"api_key\":\"#{s_deep}\"}" + ('}' * 72)
    A::Wire.build({method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'}, body: deep_body}, resp, limit: 4_194_304)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_deep}", A::SECRET_REGISTRY.snapshot)

    wide_body = '{"model":"gpt-4o","items":[' + ('1,' * 100_050) + "{\"client_secret\":\"#{s_wide}\"}]}"
    A::Wire.build({method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'}, body: wide_body}, resp, limit: 4_194_304)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_wide}", A::SECRET_REGISTRY.snapshot)

    wide_obj_body = '{"items":[' + ('{"ordinary":"text"},' * 100_050) + "{\"client_secret\":\"#{s_wide_obj}\"}]}"
    A::Wire.build({method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'}, body: wide_obj_body}, resp, limit: 8_388_608)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_wide_obj}", A::SECRET_REGISTRY.snapshot)
  end

  def test_net_http_stringio_and_multipart_oversized_text_fields_learn_credentials
    s_sio = "B1-NETHTTP-SIO-#{SecureRandom.hex(6)}"
    s_mp = "B1-MULTIPART-FIELD-#{SecureRandom.hex(6)}"
    s_stream = "B1-MULTIPART-STREAM-#{SecureRandom.hex(6)}"

    # Direct StringIO fallback via NetHTTP#request wrapper with mock super
    sio_payload = JSON.generate(model: 'gpt-4o', messages: [{role: 'user', content: 'z' * 512}], api_key: s_sio)
    io = StringIO.new(sio_payload)
    req = Net::HTTP::Post.new('/v1/chat/completions', {'content-type' => 'application/json'})
    req.body_stream = io

    prev_cfg = A.instance_variable_get(:@config)
    A.instance_variable_set(:@config, A::Config.new({wire_max_body_bytes: 128}, env: {}))
    A.stub(:capture_allowed?, true) do
      A.stub(:transport_enabled?, ->(n) { n == 'net_http' }) do
        A.stub(:emit, ->(*) { nil }) do
          klass = Class.new do
            attr_reader :use_ssl, :address, :port
            alias use_ssl? use_ssl
            def initialize = (@use_ssl = true; @address = 'api.openai.com'; @port = 443)
            def request(_req, _body = nil) = Net::HTTPOK.new('1.1', '200', 'OK')
          end
          klass.prepend(A::NetHTTP)
          klass.new.request(req)
        end
      end
    end

    # Wire.multipart & Upload::MultipartReader with text field > 65_536 bytes
    boundary = 'b1testbound'
    big_field = "{\"padding\":\"#{'a' * 70_000}\",\"api_key\":\"#{s_mp}\"}"
    mp_body = "--#{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\nwhisper-1\r\n" \
              "--#{boundary}\r\nContent-Disposition: form-data; name=\"settings\"\r\n\r\n#{big_field}\r\n" \
              "--#{boundary}--\r\n"
    A::Wire.multipart(mp_body, "multipart/form-data; boundary=#{boundary}")

    reader = A::MultipartReader.new("multipart/form-data; boundary=#{boundary}")
    stream_body = mp_body.sub(s_mp, s_stream)
    0.step(stream_body.bytesize - 1, 17_000) { |off| reader.feed(stream_body.byteslice(off, 17_000)) }
    assert reader.complete

    s_trunc = "STREAM-TRUNC-SECRET-#{SecureRandom.hex(6)}"
    trunc_cap = A::Capture.new('POST', 'https://api.openai.com/v1/audio/transcriptions', {'content-type' => "multipart/form-data; boundary=#{boundary}"}, nil)
    trunc_cap.upload_reader = A::MultipartReader.new("multipart/form-data; boundary=#{boundary}")
    trunc_mp = "--#{boundary}\r\nContent-Disposition: form-data; name=\"cfg\"\r\n\r\n{\"padding\":\"#{'x' * 70_000}\",\"api_key\":\"#{s_trunc}\"}"
    trunc_cap.upload_reader.feed(trunc_mp)
    trunc_cap.finish

    snap = A::SECRET_REGISTRY.snapshot
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_sio}", snap)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_mp}", snap)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_stream}", snap)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_trunc}", snap)
  ensure
    A.instance_variable_set(:@config, prev_cfg)
  end

  def test_b1_fallback_respects_exclusions_binary_and_using_session_id_exemption
    sess = "SESSION-KEEP-#{SecureRandom.hex(6)}"
    real_sec = "REAL-KEY-HIDE-#{SecureRandom.hex(6)}"
    excl_tok = "ORDINARY-METRIC-VALUE-#{SecureRandom.hex(6)}"
    bin_tok = "BINARY-AUDIO-BYTES-#{SecureRandom.hex(6)}"
    resp = {status: 200, headers: {'content-type' => 'application/json'}, body: '{"id":"ok"}', size: 11}

    body = "{\"session_id\":\"#{sess}\",\"prompt_tokens\":\"#{excl_tok}\",\"api_key\":\"#{real_sec}\",\"broken\":["
    A::Wire.build({method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'application/json'}, body: body, session_id: sess}, resp, limit: 4096)

    # Binary content-types must never be scanned for credentials
    A::Privacy.observe_raw_body_credentials("{\"api_key\":\"#{bin_tok}\"}", 'audio/mpeg', nil)

    snap = A::SECRET_REGISTRY.snapshot
    assert_equal "echo #{sess}", A::Privacy.scrub("echo #{sess}", snap)
    assert_equal "echo #{excl_tok}", A::Privacy.scrub("echo #{excl_tok}", snap)
    assert_equal "echo #{bin_tok}", A::Privacy.scrub("echo #{bin_tok}", snap)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{real_sec}", snap)
  end
end
