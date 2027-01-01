# frozen_string_literal: true
require 'securerandom'
require 'stringio'
require 'httpx'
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

  def test_nested_credential_objects_and_wide_readings_stay_linear_and_learn_tail_credentials
    s_nested = "B1-DEEP-NEST-OBJ-#{SecureRandom.hex(6)}"
    s_wide_end = "B1-WIDE-530K-END-#{SecureRandom.hex(6)}"
    s_wide_eq = "B1-WIDE-530K-EQ-#{SecureRandom.hex(6)}"
    s_sub = "B1-SUBTREE-PAD-#{SecureRandom.hex(6)}"
    s_rep_c = "B1-REP-COLON-#{SecureRandom.hex(6)}"
    s_rep_e = "B1-REP-EQ-#{SecureRandom.hex(6)}"

    # Deeply nested credential objects (10k levels) must complete in O(N), not O(N^2).
    nested_body = ('{"api_key":' * 10_000) + "\"#{s_nested}\"" + ('}' * 10_000)
    t0 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    A::Privacy.observe_raw_body_credentials(nested_body, 'application/json', nil)
    elapsed_nested = Process.clock_gettime(Process::CLOCK_MONOTONIC) - t0
    assert_operator elapsed_nested, :<, 5.0, "nested raw scan took #{elapsed_nested.round(2)}s"

    # Wide readings past 524,288 colons must still learn tail JSON and query secrets.
    wide_body = '{"items":[' + ('{"k":1},' * 530_000) +
                "{\"api_key\":\"#{s_wide_end}\",\"url\":\"https://example.invalid/?token=#{s_wide_eq}\"}]}"
    t1 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    A::Privacy.observe_raw_body_credentials(wide_body, 'application/json', nil)
    elapsed_wide = Process.clock_gettime(Process::CLOCK_MONOTONIC) - t1
    assert_operator elapsed_wide, :<, 10.0, "wide raw scan took #{elapsed_wide.round(2)}s"

    snap = A::SECRET_REGISTRY.snapshot
    [s_nested, s_wide_end, s_wide_eq].each do |sec|
      assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{sec}", snap), "expected #{sec} to be learned"
    end

    # A >16 KiB string inside a credential subtree must not desynchronize closing quotes, and
    # repeated unquoted colons/equals on a single line stay linear without polluting the global registry.
    seen = []
    A.stub(:register_secret, ->(val) { seen << val; true }) do
      sub_pad = "{\"api_key\":{\"pad\":\"#{'a' * 30_000}\",\"nested_secret\":\"#{s_sub}\"}}"
      A::Privacy.observe_raw_body_credentials(sub_pad, 'application/json', nil)

      t2 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
      A::Privacy.observe_raw_body_credentials(('api_key: ' * 20_000) + "#{s_rep_c}\n", 'text/plain', nil)
      A::Privacy.observe_raw_body_credentials(('api_key=' * 20_000) + s_rep_e, 'application/x-www-form-urlencoded', nil)
      elapsed_rep = Process.clock_gettime(Process::CLOCK_MONOTONIC) - t2
      assert_operator elapsed_rep, :<, 5.0, "repeated unquoted scan took #{elapsed_rep.round(2)}s"
    end
    assert_includes seen, s_sub
    assert seen.any? { |v| v.include?(s_rep_c) }
    assert seen.any? { |v| v.include?(s_rep_e) }
  end

  def test_httpx_form_encoder_multipart_binary_skip_and_stream_boundary_secret
    s_form = "B1-HTTPX-FORM-#{SecureRandom.hex(6)}"
    s_bin = "B1-BIN-PART-#{SecureRandom.hex(6)}"
    s_mp_txt = "B1-MP-TEXT-#{SecureRandom.hex(6)}"
    s_boundary_sec = "B1-WIN-BOUND-#{SecureRandom.hex(6)}-#{'S' * 4096}"

    # 1. HTTPX::Transcoder::Form::Encoder past wire_max_body_bytes observes form credentials.
    httpx_req = HTTPX::Session.new.build_request(
      'POST',
      'https://api.openai.com/v1/chat/completions',
      form: {'api_key' => s_form, 'padding' => 'p' * 512}
    )
    httpx_req.stub(:on, ->(*) { nil }) do
      prev_cfg = A.instance_variable_get(:@config)
      begin
        A.instance_variable_set(:@config, A::Config.new({wire_max_body_bytes: 128}, env: {}))
        A.stub(:capture_allowed?, true) do
          A.stub(:transport_enabled?, ->(n) { n == 'httpx' }) do
            A.stub(:emit, ->(*) { nil }) do
              session_klass = Class.new do
                def send_requests(*requests)
                  requests.each { |r| send_request(r) }
                end
                def send_request(_req) = :ok
              end
              session_klass.prepend(A::HTTPXSession)
              session_klass.new.send(:send_requests, httpx_req)
            end
          end
        end
      ensure
        A.instance_variable_set(:@config, prev_cfg)
      end
    end

    # 2. Non-STT multipart under body limit never scans binary attachment bytes.
    boundary = 'b1nonsttbound'
    mp_body = "--#{boundary}\r\nContent-Disposition: form-data; name=\"api_key\"\r\n\r\n#{s_mp_txt}\r\n" \
              "--#{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.mp3\"\r\n" \
              "Content-Type: audio/mpeg\r\n\r\n{\"api_key\":\"#{s_bin}\"}\r\n--#{boundary}--\r\n"
    resp = {status: 200, headers: {'content-type' => 'application/json'}, body: '{"id":"ok"}', size: 11}
    A::Wire.build(
      {method: 'POST', url: 'https://api.openai.com/v1/chat/completions',
       headers: {'content-type' => "multipart/form-data; boundary=#{boundary}"}, body: mp_body},
      resp,
      limit: 4096
    )

    # 3. Streaming MultipartReader captures a 4 KiB secret straddling the 131 KiB window boundary.
    local_registry = A::SecretRegistry.new
    A.stub(:register_secret, ->(val) { local_registry.register(val) }) do
      reader = A::MultipartReader.new("multipart/form-data; boundary=#{boundary}")
      stream_field = "{\"padding\":\"#{'x' * 130_000}\",\"api_key\":\"#{s_boundary_sec}\"}"
      stream_body = "--#{boundary}\r\nContent-Disposition: form-data; name=\"cfg\"\r\n\r\n#{stream_field}\r\n--#{boundary}--\r\n"
      0.step(stream_body.bytesize - 1, 16_384) { |off| reader.feed(stream_body.byteslice(off, 16_384)) }
      assert reader.complete
    end
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_boundary_sec}", local_registry.snapshot)

    snap = A::SECRET_REGISTRY.snapshot
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_form}", snap)
    assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{s_mp_txt}", snap)
    assert_equal "echo #{s_bin}", A::Privacy.scrub("echo #{s_bin}", snap)
  end


  def test_raw_discovery_bounds_work_and_prevents_registry_eviction_on_large_repetitive_bodies
    prev_cfg = A.instance_variable_get(:@config)
    A.instance_variable_set(:@config, A::Config.new({}, env: {}))
    local_registry = A::SecretRegistry.new
    canary = "CANARY-KEEP-#{SecureRandom.hex(8)}"
    local_registry.register(canary)
    resp = {status: 200, headers: {'content-type' => 'application/json'}, body: '{"id":"ok"}', size: 11}

    A.stub(:register_secret, ->(val) { local_registry.register(val) }) do
      # 1. 4.5 MiB over-limit JSON chat body with repeated api_key= and " api_key: " must stay fast and keep canary.
      ['api_key=', ' api_key: '].each do |pattern|
        payload = '{"model":"gpt-4o","messages":[{"role":"user","content":"' + (pattern * ((4_500_000 / pattern.bytesize) + 1)) + '"}]}'
        t0 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
        cap = A::Capture.new('POST', 'https://api.openai.com/v1/chat/completions', {'content-type' => 'application/json'}, payload)
        elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - t0
        assert_equal true, cap.request[:truncated]
        assert_operator elapsed, :<, 2.0, "expected over-limit #{pattern.inspect} scan < 2.0s, took #{elapsed.round(3)}s"
        assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{canary}", local_registry.snapshot),
                     "canary evicted by #{pattern.inspect} body"
      end

      # 2. Multi-MiB LF-only text/plain body with repeated password: lines must stay fast and keep canary.
      lf_body = (0...120_000).map { |i| "password: val_#{i}_#{i.to_s(16).rjust(8, '0')}" }.join("\n")
      assert_operator lf_body.bytesize, :>, 3_000_000
      t0 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
      A::Wire.build(
        {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'text/plain'}, body: lf_body},
        resp,
        limit: 4_194_304
      )
      elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - t0
      assert_operator elapsed, :<, 2.0, "expected multi-MiB LF-only password: scan < 2.0s, took #{elapsed.round(3)}s"
      assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{canary}", local_registry.snapshot)

      # 3. 1100 password: <v> lines in a 34 KB text/plain body must not evict canary from 1024-entry LRU.
      evict_body = (0...1100).map { |i| "password: evict_val_#{i}_#{SecureRandom.hex(4)}" }.join("\n")
      A::Wire.build(
        {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'text/plain'}, body: evict_body},
        resp,
        limit: 65_536
      )
      assert_equal 'echo <redacted>', A::Privacy.scrub("echo #{canary}", local_registry.snapshot)

      # 4. Unquoted colon-pair scan reads one token (not multi-word prose).
      prose = 'please summarise the release notes'
      A::Wire.build(
        {method: 'POST', url: 'https://api.openai.com/v1/chat/completions', headers: {'content-type' => 'text/plain'}, body: "token: #{prose}\n"},
        resp,
        limit: 4096
      )
      assert_equal "echo #{prose}", A::Privacy.scrub("echo #{prose}", local_registry.snapshot)
    end
  ensure
    A.instance_variable_set(:@config, prev_cfg)
  end
end
