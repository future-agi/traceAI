# frozen_string_literal: true
require_relative 'test_proxy_and_mime_scrubbing'
require 'tempfile'

class PrivacyCatalogTest < Minitest::Test
  A = TraceAI::Auto
  P = A::Privacy
  SPEC = File.expand_path('../../spec/auto-instrumentation', __dir__)
  SHIPPING = File.expand_path('../lib/traceai/auto', __dir__)

  def test_s6_catalog_and_fixtures_are_byte_identical
    %w[privacy.json privacy-fixtures.json].each do |name|
      assert_equal File.binread(File.join(SPEC, name)), File.binread(File.join(SHIPPING, name)), name
    end
  end

  def test_s6_every_spec_privacy_fixture
    cases = JSON.parse(File.read(File.join(SHIPPING, 'privacy-fixtures.json'), encoding: 'UTF-8')).fetch('cases')
    failures = []
    cases.each do |fixture|
      input = fixture.fetch('input')
      begin
        hints = P.index_hints(input.fetch('siblings', {}))
        # The export entry: the BASE walk, then the emit step that sweeps each exported string.
        actual = P.export_value(input['value'], input.fetch('known_secrets', []), input['path'], 0, P::Budget.new, false, false, hints, input['site'] != 'free_text_urls')
        if actual == fixture['expected']
          assert_equal fixture['expected'], actual, fixture['name']
          again = P.export_value(actual, input.fetch('known_secrets', []), input['path'], 0, P::Budget.new, false, false, hints, input['site'] != 'free_text_urls')
          failures << "#{fixture['name']}: sanitizer is not idempotent" unless again == actual
        else
          failures << "#{fixture['name']}: expected #{fixture['expected'].inspect}, got #{actual.inspect}"
        end
      rescue StandardError => error
        failures << "#{fixture['name']}: #{error.class}"
      end
    end
    assert_empty failures, "#{failures.length}/#{cases.length} privacy fixtures failed:\n" + failures.join("\n")
  end

  # Runtime strings, not JSON source. Each named row exercises both fixture
  # sites, including a second complete export with the same snapshot.
  r = P::REDACTED
  fable = ['FABLE/123']
  bs = '\\'
  url = 'go https:\/\/h.invalid\/p?'
  rows = [
    ['mixed-escape', 'pre "F\u0041BLE\/123" post', "pre \"#{r}\" post", fable],
    ['backslash-quoted', 'pre \"FABLE\/123\" post', 'pre \"' + r + '\" post', fable],
    ['unicode-escape', 'xF\u0041BLE/123y', "x#{r}y", fable],
    ['surrogate-pair', 'xFABLE\uD83D\uDE80123y', "x#{r}y", ["FABLE\u{1f680}123"]],
    ['quote-backslash', 'xFABLE\"' + bs * 2 + '123y', "x#{r}y", ['FABLE"\123']],
    ['public-escape-beside-hit', '"a\/b" F\u0041BLE\/123', '"a\/b" ' + r, fable],
    ['unpaired-high-surrogate', 'x\uD83D\u0046ABLE\/123y', 'x\uD83D' + r + 'y', fable],
    ['unpaired-low-surrogate', 'x\uDE80F\u0041BLE\/123y', 'x\uDE80' + r + 'y', fable],
    ['invalid-escape', 'x\qF\u0041BLE\/123y', 'x\q' + r + 'y', fable],
    ['truncated-escape', 'x\u12F\u0041BLE\/123y', 'x\u12' + r + 'y', fable],
    ['userinfo', 'go https:\/\/user:pass@host/ now', 'go https:\/\/' + r + '@host/ now', []],
    ['userinfo-escaped-colon-at', 'go HTTPS:\/\/al\u003Apw\u0040h.invalid\/p now',
     'go HTTPS:\/\/' + r + '\u0040h.invalid\/p now', []],
    ['query-value', url + 's\u0076=demo&model=ok#f', url + 's\u0076=' + r + '&model=ok#f', []],
    ['control-double-escaped', 'a FABLE' + bs * 2 + '/123 b F' + bs * 2 + 'u0041BLE/123 c', nil, fable],
    ['control-case', 'fABLE\/123 and F\u0061BLE\/123', nil, fable],
    ['control-double-escaped-url', 'go https:' + bs * 2 + '/' + bs * 2 + '/user:pass@host/ now', nil, []],
    ['control-userinfo-name-only', 'go https:\/\/name@h.invalid\/p now', nil, []],
    ['control-plain-backslashes', 'C:\temp\new folder\q.txt and https:\/\/example.invalid\/docs?page=2', nil, fable],
    ['control-budget-at-max', url + '0\u002e' * (P::MAX_DEPTH - 1) + 'field=demo now', nil, []],
    ['budget-over-max', url + '0\u002e' * P::MAX_DEPTH + 'field=demo now', r, []]
  ]
  rows.each do |label, text, clean, secrets|
    %w[prose json].each do |site|
      name = "escaped-spelling-#{label}-#{site}"
      define_method("test_#{name.tr('-', '_')}") do
        expected_text = clean || text
        if label == 'budget-over-max'
          assert_raises(P::EscapedBudget) { P.export_text(text, secrets, P::Budget.new) }
        else
          assert_equal expected_text, P.export_text(text, secrets, P::Budget.new), name
        end
        framed = site == 'json'
        value = framed ? {'message' => text} : text
        expected = framed && label != 'budget-over-max' ? {'message' => expected_text} : expected_text
        export = ->(v) { P.export_value(v, secrets, '', 0, P::Budget.new, false, false, {}, framed) }
        actual = export.call(value)
        assert_equal expected, actual, name
        assert_equal actual, export.call(actual), "#{name}: second export"
      end
    end
  end

  def test_escaped_spelling_map_key
    key = 'F\u0041BLE\/123 note'
    public_key = '<redacted> note'
    secrets = ['FABLE/123']
    [{key => 'keep', 'model' => 'keep'}, {key => 'keep', public_key => 'other', 'model' => 'keep'}].each do |value|
      actual = P.export_value(value, secrets)
      assert_equal({public_key => (value.key?(public_key) ? P::REDACTED : 'keep'), 'model' => 'keep'}, actual)
      assert_equal actual, P.export_value(actual, secrets)
    end
  end

  def test_escaped_spelling_edit_union_and_fragment_closure
    source = 'é https:\/\/us:pa\u0073s@host/ and ?s\u0076=abc<omitted: media>&x=ok'
    expected = 'é https:\/\/<redacted>/ and ?s\u0076=<redacted><omitted: media>&x=ok'
    assert_equal expected, P.export_text(source, ['pass@host'], P::Budget.new)
    source = 'pre F\u0041BLE\/123tail post'
    secrets = ['FABLE/123', 'zzzzztail']
    actual = P.export_text(source, secrets, P::Budget.new)
    assert_equal 'pre <redacted> post', actual
    assert_equal actual, P.export_value(actual, secrets)
  end

  def test_escaped_spelling_query_media_and_second_question_own_only_the_value
    prefix = 'https:\/\/h.invalid\/p?'
    text = prefix + 'audio=AQIDBA==&x=y?%73%76=demo&model=ok#keep'
    expected = prefix + 'audio=<omitted: 8 base64 chars>&x=y?%73%76=<redacted>&model=ok#keep'
    actual = P.export_text(text, [], P::Budget.new)
    assert_equal expected, actual
    assert_equal actual, P.export_text(actual, [], P::Budget.new)
  end

  def test_escaped_spelling_document_leaves_and_provider_byte_alias
    secrets = ['FABLE/123']
    literal = 'FABLE\/123'
    source = A::Codec.generate({'message' => literal, literal + ' note' => 'keep', 'other' => 'a\/b'})
    actual = P.export_value(source, secrets)
    assert_equal({'message' => P::REDACTED, '<redacted> note' => 'keep', 'other' => 'a\/b'}, A::Codec.parse(actual))
    assert_equal actual, P.export_value(actual, secrets)
    untouched = '{ "other" : "a\/b" }'
    assert_equal untouched, P.export_value(untouched, secrets)

    entry = {'token' => literal, 'bytes' => literal.bytes}
    response = {'choices' => [{'logprobs' => {'content' => [entry]}}]}
    clean = P.scrub_provider_response(response, secrets).dig('choices', 0, 'logprobs', 'content', 0)
    assert_equal({'token' => P::REDACTED, 'bytes' => P::REDACTED}, clean)
    assert_equal literal.bytes, entry['bytes']
  end

  # Golden "discarded document member": of two members with one name the parser keeps the last, so an unchanged parsed
  # document cannot vouch for the earlier one. Its escaped registered secret (in the value, in a key of a discarded
  # subtree, or in a discarded value that is itself a document) must not survive by reuse of the original text: the
  # document is serialized again from what the parser kept. Both the emit step alone and the whole export.
  def test_escaped_spelling_discarded_document_member
    secrets = ['FABLE/123']
    bs = '\\'
    spelled = 'FABLE' + bs * 2 + '/123'
    inner = '{"m":"' + spelled + '"}'
    {
      '{"m":"' + spelled + '","m":"public"}' => '{"m":"public"}',
      '{"m":{"' + spelled + '":1},"m":"public"}' => '{"m":"public"}',
      '{"d":' + A::Codec.generate(inner) + ',"d":"x"}' => '{"d":"x"}'
    }.each do |source, expected|
      assert_equal expected, P.emit(source, secrets), source
      actual = P.export_value(source, secrets)
      assert_equal expected, actual, source
      assert_equal actual, P.export_value(actual, secrets), source
    end
  end

  # The same inside a nested document: a document leaf whose own text repeats a member name is not reused either, and
  # the enclosing document is serialized again around it.
  def test_escaped_spelling_discarded_document_member_in_a_nested_document
    secrets = ['FABLE/123']
    source = A::Codec.generate({'doc' => '{"m":"FABLE' + '\\' * 2 + '/123","m":"public"}'})
    expected = A::Codec.generate({'doc' => '{"m":"public"}'})
    assert_equal expected, P.emit(source, secrets)
    actual = P.export_value(source, secrets)
    assert_equal expected, actual
    refute_includes actual, 'FABLE'
    assert_equal actual, P.export_value(actual, secrets)
  end

  # A discarded member whose secret is spelled with one JSON escape: its logical text holds no backslash any more, and it
  # is the registered secret itself. The document repeats a member name, so it is serialized again from what the parser
  # kept, by the emit step alone and by the whole export.
  def test_discarded_member_with_a_single_escape_secret
    secrets = ['FABLE/123']
    source = '{"m":"FABLE\/123","m":"public"}'
    expected = '{"m":"public"}'
    assert_equal expected, P.emit(source, secrets)
    actual = P.export_value(source, secrets)
    assert_equal expected, actual
    refute_includes actual, 'FABLE'
    assert_equal actual, P.export_value(actual, secrets)
  end

  # A credential-named key (api_key, a catalog seed name) inside a discarded subtree was never read by the name rule. The
  # whole export writes what the parser kept. The emit step alone is not asked: the text has no backslash, so it is no
  # escaped spelling, and credential names are the BASE walk's to read.
  def test_discarded_subtree_with_a_credential_named_key
    source = '{"m":{"api_key":"sk-live-x"},"m":"ok"}'
    actual = P.export_value(source, [])
    assert_equal '{"m":"ok"}', actual
    refute_includes actual, 'sk-live-x'
    refute_includes actual, 'api_key'
    assert_equal actual, P.export_value(actual, [])
  end

  # Control with no hit: a repeated member name alone is enough to write the document again, as the parser kept it (the
  # last "m"), never the original text: {"m":"a","m":"b"} exports as {"m":"b"}.
  def test_repeated_member_name_without_a_hit_is_written_as_parsed
    actual = P.export_value('{"m":"a","m":"b"}', [])
    assert_equal '{"m":"b"}', actual
    assert_equal actual, P.export_value(actual, [])
  end

  # Control: a document that repeats no member name keeps its exact bytes (spacing, number spelling, escapes), by the
  # emit step alone and by the whole export.
  def test_document_without_repeated_names_keeps_its_bytes
    secrets = ['FABLE/123']
    source = "{ \"n\" : 1.50 ,\n  \"list\":[ 1E2 , -7 ] , \"u\" : \"a\\/b\\u0041\" }"
    assert_equal source, P.emit(source, secrets)
    assert_equal source, P.export_value(source, secrets)
  end

  def test_escaped_spelling_short_controls_and_match_boundaries
    assert_equal P::REDACTED, P.export_text('abc\b\f\n\r\t', ["abc\b\f\n\r\t"], P::Budget.new)
    ['\\q', '\\uD800', P::REDACTED, '<omitted: media>'].each do |boundary|
      source = 'FABLE' + boundary + '\/123'
      assert_equal source, P.export_text(source, ['FABLE' + boundary + '/123'], P::Budget.new)
    end
    prefix = 'log password' + '\\' + 'u003d'
    assert_equal prefix + P::REDACTED, P.export_text(prefix + 'FABLE\/123 tail', ['FABLE/123'], P::Budget.new)
  end

  def test_escaped_spelling_text_budget_is_shared_with_the_base
    budget = P::Budget.new
    text = 'no match \/'
    budget.spend(P::CATALOG['limits']['max_text_chars'] - text.bytesize)
    assert_equal text, P.export_text(text, [], budget)
    assert_raises(P::EscapedBudget) { P.export_text(text, [], budget) }
  end

  def test_escaped_spelling_decoder_reads_each_escape_once
    text = 'https:\q/"\uD800 ' * 10_000
    reader = A::Codec.method(:string_escape)
    calls = 0
    probe = lambda do |raw, at|
      calls += 1
      raise Minitest::Assertion, 're-read an escape' if calls > 20_000
      reader.call(raw, at)
    end
    A::Codec.stub(:string_escape, probe) do
      assert_equal text, P.export_text(text, ['FABLE/123'], P::Budget.new)
    end
    assert_equal 20_000, calls
  end

  def test_s6_credential_catalog_is_consistent_in_all_harvesting_sites
    names = P::CATALOG['credentials']['patterns'].map { |item| item['example'] }
    names += P::CATALOG['credentials']['seed_names']
    names += ['secret.max_tokens', 'client_secret_tokens', 'credentials.nested.value', 'metadata[0].x_vault_token']
    names.each do |name|
      value = 's6-native-credential-12345678'
      captured = []
      A.stub(:register_secret, ->(secret) { captured << secret }) do
        P.observe_request({name => value}, '')
        P.observe_request({}, '/path?' + name + '=' + value)
        P.observe_body_credentials({name => value})
      end
      assert_equal [value], captured.uniq, name
      assert_operator captured.length, :>=, 4, name
      assert_equal P::REDACTED, P.scrub(value, [], name), name
      assert_equal '/path?' + name + '=<redacted>', P.scrub('/path?' + name + '=' + value), name
    end
    P::CATALOG['credentials']['exclusions'].each do |rule|
      rule['examples'].each do |name|
        captured = []
        A.stub(:register_secret, ->(secret) { captured << secret }) do
          P.observe_request({name => 'ordinary-metric-12345678'}, '/path?' + name + '=ordinary-metric-12345678')
          P.observe_body_credentials({name => {'counter' => 'ordinary-metric-12345678'}})
        end
        assert_empty captured, name
      end
    end
  end

  def test_s6_harvesting_preserves_credential_ancestry_without_a_generic_logprob_exemption
    value = 's6-body-credential-12345678'
    captured = []
    # Catalog v3 has no name/path exemption for logprob tokens. Only the
    # explicit provider-response entry point may treat them as model text.
    A.stub(:register_secret, ->(secret) { captured << secret }) do
      P.observe_body_credentials({'credentials' => {'nested' => [value]},
                                 'choices' => [{'logprobs' => {'content' => [{'token' => 'ordinary-token-text-12345678'}]}}]})
    end
    assert_equal [value, 'ordinary-token-text-12345678'], captured
    assert_equal({'credentials' => '<redacted>'}, P.scrub({'credentials' => {'nested' => [value]}}))
    captured.clear
    A.stub(:register_secret, ->(secret) { captured << secret }) do
      P.observe_request({}, '/path#fragment?token=' + value)
    end
    assert_empty captured
  end

  def test_s6_media_hint_index_is_bounded_and_does_not_bleed_across_siblings
    too_many = Array.new(P::CATALOG['limits']['max_nodes'] + 1, 'audio/pcm')
    assert_raises(P::Limit) { P.scrub({'mime_type' => too_many, 'content' => 'AQIDBA=='}) }
    value = {'parts' => [{'mime_type' => 'audio/pcm', 'content' => 'AQIDBA=='}, {'content' => 'AQIDBA=='}],
             'ordinary' => {'content' => 'AQIDBA=='}}
    expected = {'parts' => [{'mime_type' => 'audio/pcm', 'content' => '<omitted: 8 base64 chars>'}, {'content' => 'AQIDBA=='}],
                'ordinary' => {'content' => 'AQIDBA=='}}
    assert_equal expected, P.scrub(value)
    assert_equal 'AQIDBA==', value['parts'][0]['content']
    # A path of up to limits.max_depth components is read; a longer one exports the whole value as the placeholder
    # (shared spec v4 depth budget), never a Limit.
    path = ('ordinary.' * (P::CATALOG['limits']['max_depth'] - 1)) + 'content'
    assert_equal 'words', P.scrub('words', [], path)
    path = ('ordinary.' * 2_000) + 'content'
    assert_equal P::REDACTED, P.scrub('words', [], path)
  end

  def test_s6_atomic_credential_pair_precedence_and_missing_half_warnings
    file = Tempfile.new(['s6-config', '.toml'], File.join(ROOT, '.bundle/tmp'))
    file.write("api_key = \"file-api-12345678\"\nsecret_key = \"file-secret-12345678\"\nproject_name = \"file-project\"\n")
    file.close
    env = {'FI_CONFIG_FILE' => file.path, 'FI_API_KEY' => 'env-api-12345678', 'FI_PROJECT_NAME' => 'env-project'}
    config = nil
    _, stderr = capture_io { config = A::Config.new({}, env: env) }
    assert_equal ['file-api-12345678', 'file-secret-12345678'], [config['api_key'], config['secret_key']]
    assert_equal 'env-project', config['project_name']
    assert_equal 1, stderr.lines.length
    assert_includes stderr, 'environment credential pair ignored: missing FI_SECRET_KEY'
    refute_includes stderr, '12345678'
    assert config.credentials?

    env['FI_SECRET_KEY'] = 'env-secret-12345678'
    _, stderr = capture_io { config = A::Config.new({secret_key: 'explicit-orphan-12345678'}, env: env) }
    assert_equal ['env-api-12345678', 'env-secret-12345678'], [config['api_key'], config['secret_key']]
    assert_includes stderr, 'explicit arguments credential pair ignored: missing FI_API_KEY'
    assert_equal 1, stderr.lines.length
    explicit = {api_key: 'explicit-api-12345678', secret_key: 'explicit-secret-12345678'}
    config = A::Config.new(explicit, env: env)
    assert_equal explicit.values, [config['api_key'], config['secret_key']]
    assert_empty config.warnings

    file.open; file.truncate(0); file.write("secret_key = \"file-orphan-12345678\"\n"); file.close
    _, stderr = capture_io { config = A::Config.new({}, env: env.reject { |key, _| key == 'FI_SECRET_KEY' }) }
    refute config.credentials?
    assert_nil config['api_key']; assert_nil config['secret_key']
    assert_equal 2, stderr.lines.length
    assert_includes stderr, 'config file credential pair ignored: missing FI_API_KEY'
    _, stderr = capture_io { config = A::Config.new({api_key: '', secret_key: 'explicit-orphan-12345678'}, env: {}) }
    refute config.credentials?
    assert_equal 1, stderr.lines.length
  ensure
    file&.unlink
  end
end

class ExportBoundaryTest
  def test_escaped_spelling_snapshot_uses_one_registry_read
    source = 'pre \"FABLE\/123\" post'
    original = record
    original.name = source
    original.attributes = {source => source}
    registry = A::SecretRegistry.new
    registry.register('FABLE/123')
    reads = 0
    copy = A.stub(:secret_values, -> { reads += 1; registry.snapshot }) do
      P.snapshot(original, A::ExportResource.new({}), A::Config.new({}, env: {}))
    end
    expected = 'pre \"<redacted>\" post'
    assert_equal expected, copy.name
    assert_equal({expected => expected}, copy.attributes)
    assert_equal 1, reads
    assert_equal source, original.name
    assert_equal({source => source}, original.attributes)
  end

  # The production final-emit path (Privacy.snapshot, then the OTLP payload): a span name, an attribute key and an
  # attribute value that are each a bare escaped spelling of a registered secret export as the placeholder; exporting
  # the result again changes nothing; an unregistered look-alike is kept as written. One registry read per span.
  def test_escaped_spelling_name_key_and_value_reach_the_export_as_the_placeholder
    spelled = 'FABLE\/123'
    look_alike = 'FABLE\/124'
    registry = A::SecretRegistry.new
    registry.register('FABLE/123')
    reads = 0
    export = lambda do |name, attributes|
      span = record
      span.name = name
      span.attributes = attributes
      A.stub(:secret_values, -> { reads += 1; registry.snapshot }) do
        P.snapshot(span, A::ExportResource.new({}), A::Config.new({}, env: {}))
      end
    end
    copy = export.call(spelled, {spelled => spelled, 'app.note' => look_alike})
    assert_equal P::REDACTED, copy.name
    assert_equal({P::REDACTED => P::REDACTED, 'app.note' => look_alike}, copy.attributes)
    encoded = A::Protobuf.encode([copy])
    refute_includes encoded, spelled
    assert_includes encoded, look_alike
    again = export.call(copy.name, copy.attributes)
    assert_equal copy.name, again.name
    assert_equal copy.attributes, again.attributes
    kept = export.call(look_alike, {look_alike => look_alike})
    assert_equal look_alike, kept.name
    assert_equal({look_alike => look_alike}, kept.attributes)
    assert_equal 3, reads
  end

  # A span whose content fails takes the fallback. It reads the snapshot the span already took (a failed media admission
  # fails after that read), or reads the registry once for the whole fallback when the failure came first (an admission
  # record that is no map): one registry read per span either way, and the recovered name is scrubbed with that read.
  def test_snapshot_fallback_reads_the_registry_once
    registry = A::SecretRegistry.new
    registry.register('FABLE/123')
    [{failed: true}, 'not an admission record'].each do |admission|
      span = record
      span.name = 'safe-name FABLE/123'
      span.attributes = {'gen_ai.usage.input_tokens' => 7}
      span.instance_variable_set(:@traceai_media, admission)
      reads = 0
      copy = A.stub(:secret_values, -> { reads += 1; registry.snapshot }) do
        P.snapshot(span, A::ExportResource.new({}), A::Config.new({}, env: {}))
      end
      assert_equal 1, reads, admission.inspect
      assert_equal 'safe-name <redacted>', copy.name, admission.inspect
      assert_equal({'gen_ai.usage.input_tokens' => 7}, copy.attributes, admission.inspect)
    end
  end
end

class EndToEndTest
  def test_s6_credential_marked_headers_on_both_covered_transports
    %w[net_http httpx].each do |transport|
      %w[x-access-token private-token x-vault-token].each do |header|
        assert_header_echo(transport, header, "s6-#{transport}-#{header}-12345678")
      end
    end
  end

  def test_s6_mime_content_and_response_query_credentials_in_detached_otlp
    audio = audio_attributes.fetch('input.audio.0')
    attributes = {
      'gen_ai.input.messages' => JSON.generate([{type: 'blob', mime_type: 'audio/wav', content: audio}]),
      'input.attachment.0.content' => audio,
      'input.attachment.0.mime_type' => 'audio/wav',
      'ordinary' => 'visible'
    }
    assert_media_export(attributes, [audio], %w[gen_ai.input.messages input.attachment.0.content],
                                  {'input.attachment.0.mime_type' => 'audio/wav', 'ordinary' => 'visible'})
    names = %w[client_secret password refresh_token api-key]
    values = names.to_h { |name| [name, "s6-returned-#{name}-12345678"] }
    url = 'https://example.invalid/object?' + values.map { |name, value| name + '=' + value }.join('&') + '&signature=control'
    @provider.stop
    @provider = MockHTTP.new { |_| [200, {'Content-Type' => 'application/json'}, JSON.generate(choices: [{message: {content: url}}])] }
    code = app_sdk + <<~RUBY
      require 'net/http'
      memory = OpenTelemetry::SDK::Trace::Export::InMemorySpanExporter.new
      OpenTelemetry.tracer_provider.add_span_processor(OpenTelemetry::SDK::Trace::Export::SimpleSpanProcessor.new(memory))
      OpenTelemetry.tracer_provider.tracer('app').in_span('s6-response-urls', attributes: {'gen_ai.span.kind' => 'CHAIN'}) do |span|
        response = Net::HTTP.post(URI('#{@provider.url}/v1/chat/completions'), '{"model":"m","messages":[]}', {'content-type' => 'application/json'})
        span.set_attribute('output.value', response.body)
        span.add_event('response', attributes: {'output.value' => response.body})
      end
      TraceAI::Auto.flush
      abort 'host exporter mutated' unless memory.finished_spans.find { |span| span.name == 's6-response-urls' }.attributes['output.value'].include?(#{url.inspect})
      puts 'APPLICATION_RAN'
    RUBY
    stdout, stderr, status = app(code)
    assert status.success?, stderr
    assert_equal "APPLICATION_RAN\n", stdout
    spans = export_spans.map(&:first)
    assert_equal 2, spans.length
    values.each_value { |value| refute_includes spans.map(&:to_h).to_s, value }
    assert_includes spans.map(&:to_h).to_s, 'client_secret=<redacted>'
    assert_equal 1, @provider.requests.size
  end
end
