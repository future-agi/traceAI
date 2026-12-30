# frozen_string_literal: true
require 'json'
require_relative 'test_helper'
require_relative '../lib/traceai/auto/agent'
require_relative '../lib/traceai/auto/privacy'
require_relative '../lib/traceai/auto/export'

# The shared credential rule. Its word lists and examples are in spec/auto-instrumentation and are the same for every SDK.
class CredentialRuleTest < Minitest::Test
  A = TraceAI::Auto
  P = A::Privacy
  R = '<redacted>'
  SPEC = File.expand_path('../../spec/auto-instrumentation', __dir__)
  SHIPPING = File.expand_path('../lib/traceai/auto', __dir__)
  EXAMPLES = File.join(SPEC, 'credential-rule-fixtures.jsonl')
  KNOWN = ['fi-secret-key-000001'].freeze

  def export(value, key = 'input.value', secrets = KNOWN) = P.export_value(value, secrets, key)
  def kept(text) = assert_equal(text, export(text))

  # What Future AGI receives of a span with these attributes.
  def exported(attributes)
    provider = OpenTelemetry::SDK::Trace::TracerProvider.new
    span = provider.tracer('scope').start_span('span', attributes: attributes)
    span.finish
    P.snapshot(span.to_span_data, A::ExportResource.new({}), A::Config.new({}, env: {})).attributes
  end

  def test_the_shipped_word_lists_are_those_of_the_specification
    assert_equal File.binread(File.join(SPEC, 'credential-rule.json')), File.binread(File.join(SHIPPING, 'credential-rule.json'))
  end

  def test_every_shared_example_is_exported_as_the_specification_says_and_a_second_export_changes_nothing
    failures = []
    count = 0
    File.foreach(EXAMPLES, encoding: 'UTF-8') do |line|
      example = JSON.parse(line)
      # A text with a made-up key in it is stored in parts.
      %w[value expected].each { |name| example[name] = example["#{name}_parts"].join if example.key?("#{name}_parts") }
      count += 1
      out = export(example['value'], example['key'])
      failures << "#{example['id']} (#{example['kind']}): expected #{example['expected'].inspect}, got #{out.inspect}" unless out == example['expected']
      failures << "#{example['id']} (#{example['kind']}): a second export changes it" unless export(out, example['key']) == out
    end
    assert_operator count, :>, 7000
    assert_empty failures.first(20), "#{failures.length} of #{count} examples"
  end

  def test_an_evaluator_result_arrives_as_it_was_written
    ['{"pass": true, "score": 0.9}', '{"score": 1.50, "pass": "The answer is right."}', '[{"pass": 12, "fail": 0}]', 'Token: the smallest unit a model reads'].each do |text|
      kept(text)
    end
    attributes = {'output.value' => '{"pass": true, "score": 0.9}', 'eval.pass' => true, 'gpio.pin' => 17, 'metrics.pass' => 0.93, 'llm.tests-pass' => '14 of 15'}
    assert_equal attributes, exported(attributes)
  end

  def test_a_credential_is_hidden_and_the_text_around_it_stays
    assert_equal "connect with DB_PASS=#{R} and retry", export('connect with DB_PASS=hunter2xyz9 and retry')
    assert_equal %({"user": "bob",  "pass": "#{R}", "score": 1.50}), export('{"user": "bob",  "pass": "hunter2xyz9", "score": 1.50}')
    assert_equal "see https://#{R}@db.invalid/a?token=#{R}&page=2 for more", export('see https://bob:pw@db.invalid/a?token=abc&page=2 for more')
    assert_equal R, export('hunter2xyz9', 'db.pass')
    assert_equal R, export(true, 'api_key')
    assert_equal true, export(true, 'pass')
  end

  def test_a_text_that_begins_like_json_and_is_none_stays
    ['[note] the ferry leaves at 9', '{name} asked for the menu', "[1, 2, 3", '{"city": "Oslo", "temp', "{'city': 'Oslo'}", '[INFO] pass: 12, fail: 0'].each { |text| kept(text) }
    assert_equal({'output.value' => '[note] buy milk', 'gen_ai.usage.input_tokens' => 3}, exported('output.value' => '[note] buy milk', 'gen_ai.usage.input_tokens' => 3))
    assert_equal %({"city": "Oslo", "api_key": "#{R}"), export('{"city": "Oslo", "api_key": "abc')
  end

  # An id that holds a key is hidden, and two sessions stay two sessions.
  def test_a_session_user_or_conversation_id_with_a_key
    first, second = %w[a b].map { |letter| "user of sk-#{letter * 24}" }
    %w[session.id user.id gen_ai.conversation.id conversation.id].each do |name|
      marks = [first, first, second].map { |value| exported(name => value)[name] }
      assert_equal marks[0], marks[1]
      refute_equal marks[1], marks[2]
      assert_match(/\A<redacted:[0-9a-f]{12}>\z/, marks[0])
      assert_equal marks[0], exported(name => marks[0])[name]
      assert_equal 'u-42', exported(name => 'u-42')[name]
    end
    assert_equal "user of #{R}", exported('input.value' => first)['input.value']
  end

  def test_a_text_with_a_stray_byte_is_read_as_utf_8
    assert_equal "caf\uFFFD DB_PASS=#{R} end", export("caf\xE9 DB_PASS=hunter2xyz9 end")
    assert_equal "caf\uFFFD", export("caf\xE9", 'eval.pass')
    assert_equal %({"a": "caf\uFFFD", "pass": true}), export("{\"a\": \"caf\xE9\", \"pass\": true}")
  end

  # More than 32 levels are read as text, and media in a cut body is still omitted.
  def test_a_deep_document_and_media_in_a_cut_body
    deep = '{"a":' * 40 + '{"password": "hunter2xyz9", "city": "Oslo"}' + '}' * 40
    assert_equal deep.sub('hunter2xyz9', R), export(deep)
    image = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
    assert_equal %({"text": "Oslo", "image": "<omitted: #{image.length} base64 chars>", "more": [), export(%({"text": "Oslo", "image": "#{image}", "more": [))
    assert_equal '{"text": "Oslo", "data": "<omitted: 300 base64 chars>', export('{"text": "Oslo", "data": "' + 'Qk1C' * 75)
  end

  # Known secrets are found in a document at every depth, and the document keeps its spelling.
  def test_a_known_secret_in_a_document_leaves_the_rest_as_it_was
    inner = JSON.generate('note' => "key #{KNOWN.first} end", 'n' => 1)
    text = %({"a":  1.0, "text": #{JSON.generate(inner)}, "a": 2})
    assert_equal text.sub(KNOWN.first, R), export(text)
    assert_equal "{\"\u00fcber\": \"\u6a21 #{R} \u578b\"}", export("{\"\u00fcber\": \"\u6a21 #{KNOWN.first} \u578b\"}")
    # A secret and a credential that overlap are one placeholder.
    assert_equal "use password=#{R} next", export('use password=hunter2 tail-of-it next', 'input.value', ['hunter2 tail-of-it'])
    assert_equal "\u6a21 #{R}", export("\u6a21 secret-\u578b\u6a21-value", 'input.value', ["secret-\u578b\u6a21-value"])
    assert_equal "\u6a21 secret-\u6a21\u578b-value", export("\u6a21 secret-\u6a21\u578b-value", 'input.value', ["secret-\u578b\u6a21-value"])
  end

  # An answer under a word such as pass is no secret, so it is not hidden everywhere after it.
  def test_only_a_credential_of_a_request_is_remembered
    remembered = lambda do |&observe|
      seen = []
      A.stub(:register_secret, ->(value) { seen << value }) { observe.call }
      seen.uniq
    end
    answer = 'The answer is right.'
    assert_empty(remembered.call { P.observe_body_credentials({'pass' => answer, 'eval' => {'pin' => 'GPIO seventeen'}}) })
    assert_empty(remembered.call { P.observe_raw_body_credentials(%({"pass": "#{answer}"}) + '}', 'application/json') })
    assert_empty(remembered.call { P.observe_request({'X-Tests-Pass' => '14 of 15 tests'}, "https://h.invalid/?pass=#{answer.tr(' ', '+')}") })
    assert_empty(P.discover_provider_response_secrets({'pass' => answer}))
    assert_equal ['hunter2xyz9'], (remembered.call { P.observe_body_credentials({'db_pass' => 'hunter2xyz9'}) })
    assert_equal ['plain words here'], (remembered.call { P.observe_body_credentials({'api_key' => 'plain words here'}) })
    assert_equal ['hunter2xyz9'], (remembered.call { P.observe_raw_body_credentials('{"db_pass": "hunter2xyz9"}}', 'application/json') })
    assert_equal ['hunter2xyz9'], (remembered.call { P.observe_request({}, 'https://h.invalid/?db_pass=hunter2xyz9') })
  end

  # A mapping of the application: a user beside a pass makes it a password.
  def test_a_mapping_is_read_by_its_members
    assert_equal({user: 'bob', pass: R}.transform_keys(&:to_s), export({user: 'bob', pass: 'swordfish'}, nil))
    assert_equal({'pass' => 'swordfish', 'fail' => 'none'}, export({'pass' => 'swordfish', 'fail' => 'none'}, nil))
    assert_equal({'args' => [true, {'pin' => 17}]}, export({'args' => [true, {'pin' => 17}]}, nil))
  end

  # Text that repeats an unclosed or hidden piece is read in time linear in its length: twice the text takes about twice as long.
  HOSTILE = ['key=', 'password=', 'password: ', 'password="', 'password=[', 'token=x,', 'Authorization: x y ', 'Cookie: a', '--password aaaa ', 'http://a:x@', '?key=', 'eyJ-', '<a key="ab" ',
             'name="ab" ', '["ab", "', 'curl ', '\\', '\\u003d', '&quot;', '${A:-', 'A=b ', "password:\n", ';password=the ', '{"a":[', 'password=<redacted>', '-----BEGIN PGP PRIVATE KEY BLOCK-----a: n'].freeze
  SECRET = 'hunter2xyz9'
  LONG = 'Zq7Rt5Yp2Lm9Kd4X' * 30
  CREDENTIALS = [["and DB_PASS=#{SECRET} end", SECRET], ["log api_key: Kd4XZq7Rt5Yp2Lm9 end", 'Kd4XZq7Rt5Yp2Lm9'], ['x "client_secret": "Lm9Kd4XZq7Rt5Yp2" y', 'Lm9Kd4XZq7Rt5Yp2'],
                 ["the access_token = '#{LONG}' end", LONG[-20..]], ["the access_token=#{LONG}Q end", "#{LONG[-20..]}Q"], ["Authorization: Bearer #{LONG}B", "#{LONG[-20..]}B"],
                 ['see https://bob:p4ssw0rdx@h.invalid/?token=qwertz4711 end', 'p4ssw0rdx'], ['see https://h.invalid/?token=qwertz4712 end', 'qwertz4712'],
                 ['run --password c0rrecthorse9 --verbose', 'c0rrecthorse9'], ["use sk-#{'a' * 30} now", 'a' * 30]].freeze
  HOSTILE.each_with_index do |piece, index|
    define_method("test_hostile_text_#{index}_is_read_in_linear_time") do
      cost = lambda do |size|
        text = piece * (size / piece.length)
        Array.new(3) do
          start = Process.clock_gettime(Process::CLOCK_PROCESS_CPUTIME_ID)
          A::CredentialRule.edits(text)
          Process.clock_gettime(Process::CLOCK_PROCESS_CPUTIME_ID) - start
        end.min
      end
      # The look ahead of a value gets short in such a text. What is hidden after a few of the pieces is hidden after many too.
      few, many = [4, 60_000 / piece.length + 4 - (60_000 / piece.length) % 4].map do |count|
        CREDENTIALS.select { |text, secret| !A::CredentialRule.apply(before = "#{piece * count}\n#{text}", A::CredentialRule.edits(before)).include?(secret) }.map(&:last)
      end
      assert_empty few - many, piece.inspect
      assert_includes many, SECRET
      small = cost.call(20_000)
      large = cost.call(80_000)
      assert_operator large, :<, [small * 10, 0.05].max, "#{piece.inspect}: #{small.round(3)}s for 20,000 characters, #{large.round(3)}s for 80,000"
    end
  end
end
