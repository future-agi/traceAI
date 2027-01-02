# frozen_string_literal: true
require 'json'
require_relative 'test_helper'
require_relative '../lib/traceai/auto/agent'
require_relative '../lib/traceai/auto/privacy'
require_relative '../lib/traceai/auto/export'

# Credential pairs in text at the sites of an export: prose, URLs, object keys, escaped text, spans and trace states. What
# the rule itself hides and keeps is in the shared examples (test_credential_rule.rb).
class PairRuleSpecTest < Minitest::Test
  P = TraceAI::Auto::Privacy
  A = TraceAI::Auto
  R = '<redacted>'
  V = 'hunter2xyz9'

  # The export entry: the walk (P.scrub), then the emit step (P.emit).
  def prose(value, secrets = []) = P.export_value(value, secrets, nil, 0, P::Budget.new, false, false, {}, false)
  def framed(value, path = nil) = P.export_value(value, [], path)

  def test_a_pair_is_hidden_to_the_end_of_its_value
    assert_equal "connect with password=#{R} and more", prose("connect with password=#{V} and more")
    assert_equal "login password: #{R}, model=keep", prose("login password: #{V}, model=keep")
    # Text right after a placeholder is the rest of the value.
    assert_equal "api_key=#{R} next", prose("api_key=#{R}SYNTHETIC_TAIL next")
    assert_equal "run --password #{R} --model keep", prose("run --password #{V} --model keep")
    assert_equal "run --password\n\nkeep this", prose("run --password\n\nkeep this")
  end

  def test_urls_are_read_in_the_query_after_the_fragment_and_in_the_path
    assert_equal "https://example.invalid/a?token=#{R}&model=keep", framed("https://example.invalid/a?token=#{V}&model=keep")
    assert_equal "https://example.invalid/a#password=#{R}&view=1", framed("https://example.invalid/a#password=#{V}&view=1")
    assert_equal "https://example.invalid/a?next=/b?password=#{R}", framed("https://example.invalid/a?next=/b?password=#{V}")
    assert_equal "https://example.invalid/password=#{R}/next", framed("https://example.invalid/password=#{V}/next")
    assert_equal "https://example.invalid/password%3D#{R}/next", framed("https://example.invalid/password%3D#{V}/next")
    assert_equal "https://example.invalid/a?db_pwd=#{R}&model=keep", framed("https://example.invalid/a?db_pwd=#{V}&model=keep")
    assert_equal 'https://example.invalid/map?pin=4821&model=keep', framed('https://example.invalid/map?pin=4821&model=keep')
  end

  def test_map_keys_take_the_export_text_rules_and_collisions_keep_one_key
    assert_equal({"https://example.invalid/a?token=#{R}" => R}, framed({"https://example.invalid/a?token=#{V}" => 'keep'}))
    assert_equal({"a password=#{R}" => R, 'model' => 'keep'},
                 framed({"a password=#{V}" => 'one', "a password=#{V}8" => 'two', 'model' => 'keep'}))
  end

  def test_group_7_depth_budget_exports_the_whole_value_as_the_placeholder
    deep = ('a'..'z').to_a.join('.') + '.aa.bb.cc.dd.ee.ff.gg'
    assert_equal R, framed('keep', deep)
    assert_equal "x #{deep}=1 y", prose("x #{deep}=1 y")
  end

  # The export of 1.6M characters of adversarial prose (many '?', '=', long names, quoted names, --name words and URLs)
  # finishes within EXPORT_BOUND seconds per input.
  EXPORT_BOUND = 30.0
  def test_adversarial_exports_of_1_6m_characters_stay_within_the_bound
    {
      'question-capped' => '?' * 8 + 'x' * 120 + '=', 'question-pad' => '?' + 'x' * 126 + '=', 'flag-lines' => "--token\nv ",
      'long-names' => 'n' * 127 + '=v&', 'quoted-eq-control' => '"model"=v ', 'encoded-quoted' => '"model"%20\\n: "keep", ',
      'lb-escapes' => "--token\n" + '%41' * 40 + '=v ', 'word-separators' => '--token a=b:c%3Dd ', 'long-run' => BS * 4096 + 'u003b ',
      'escaped-pairs' => 'token' + EQ + 'v, ', 'escaped-quoted' => ESC + 'password' + ESC + EQ + 'v ',
      # URL path pairs and query pairs (few enough URLs to stay within the export's node budget).
      'urls' => 'https://example.invalid/' + 'a;b=1,' * 60 + '?q=' + 'x?' * 4 + 'y=1 '
    }.each do |label, unit|
      value = (unit * (1_600_000 / unit.length + 1))[0, 1_600_000]
      started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
      out = prose(value)
      elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - started
      assert_kind_of String, out, label
      assert_operator elapsed, :<, EXPORT_BOUND, "#{label}: export of 1.6M characters took #{elapsed.round(2)}s"
    end
  end

  # An '=' or ':' that is written with a JSON escape (a backslash run, at any depth, and u003d, u003D, u003a or u003A) is a
  # separator like any other. Each text at the prose site and as the "message" of a response body.
  BS = '\\'
  ESC = BS + '"'
  EQ = BS + 'u003d'
  CO = BS + 'u003A'
  ESCAPED_ROWS = [
    ["log password#{EQ}#{V} then more", "log password#{EQ}#{R} then more"],
    ["log api_key#{CO} #{V} then more", "log api_key#{CO} #{R} then more"],
    ["log password#{BS}#{EQ}#{V} then more", "log password#{BS}#{EQ}#{R} then more"],
    ["log api_token#{EQ}#{V}, model=keep", "log api_token#{EQ}#{R}, model=keep"],
    ["log #{ESC}password#{ESC}#{EQ}#{V} then more", "log #{ESC}password#{ESC}#{EQ}#{R} then more"],
    ["log #{ESC}password#{ESC}: #{ESC}#{V}#{ESC}, #{ESC}city#{ESC}: #{ESC}Oslo#{ESC}", "log #{ESC}password#{ESC}: #{ESC}#{R}#{ESC}, #{ESC}city#{ESC}: #{ESC}Oslo#{ESC}"],
    ["log model#{EQ}keep then more"] * 2,
    ["log password#{BS}u003b#{V} then more"] * 2
  ].freeze

  def test_escaped_separators_and_quotes_are_read_and_the_text_keeps_its_escapes
    ESCAPED_ROWS.each do |text, clean|
      assert_equal clean, prose(text)
      assert_equal clean, prose(clean)
      assert_equal({'message' => clean}, framed({'message' => text}, ''))
    end
    document = %({"m":"cfg password#{BS}#{EQ}#{V} end","n":"keep"})
    assert_equal document.sub(V, R), framed(document)
    assert_equal %w[m n], JSON.parse(framed(document)).keys
  end

  # Media admission reads the data URI beside a credential name, and the omission stays whole.
  def test_an_omission_marker_after_a_credential_name_stays
    value = 'order 4471 shipped to Bob Smith password' + EQ + ' data:image/png;base64,iVBORw0KGgo='
    admission = P.media_admission({'app.note' => value})
    assert admission.omitted['app.note'], 'the attribute is admitted as media'
    assert_equal '<omitted: media>', P.admitted_attributes({'app.note' => value}, admission)['app.note']
    cleaned = P.clean_string(value, [], P::Budget.new, false)
    assert_includes cleaned, '<omitted:'
    refute_includes cleaned, 'iVBOR'
    assert_equal cleaned, P.clean_string(cleaned, [], P::Budget.new, false)
  end

  # A secret that spans two members is found in the document as it is written, and one placeholder leaves it valid JSON.
  def test_secrets_and_shapes_on_raw_json_text
    key_id_json = '{"a": "AKIAIOSFODNN7EXAMPLE' + BS + 'u00e9", "b": "log password' + BS * 2 + "u003d#{V}" + '"}'
    out = P.export_value(key_id_json, [], 'note')
    assert_equal key_id_json.sub('AKIAIOSFODNN7EXAMPLE', R).sub(V, R), out
    assert_equal out, P.export_value(out, [], 'note')
    secret = 'SEC12345", "y": "RET67890'
    out = P.export_value('{"b": "keep", "x": "SEC12345", "y": "RET67890"}', [secret], 'note')
    assert_equal %({"b": "keep", "x": "#{R}"}), out
    assert_equal out, P.export_value(out, [secret], 'note')
  end

  def sdk_record(attributes)
    provider = OpenTelemetry::SDK::Trace::TracerProvider.new
    span = provider.tracer('scope', 'version').start_span('span')
    span.finish
    record = span.to_span_data
    record.attributes = attributes
    record
  end

  def export_copy(attributes) = P.snapshot(sdk_record(attributes), A::ExportResource.new({}), A::Config.new({}, env: {}))

  # Capture and export read the same name, so the export still sees its '.audio' suffix and omits the media value.
  def test_a_name_with_an_escaped_separator_keeps_its_media_decision
    key = 'z' * 140 + EQ + '.audio'
    note = 'call notes for Tuesday'
    captured = P.scrub_attributes({key => note})
    assert_equal({key => '<omitted: media>'}, captured)
    [{key => note}, captured].each { |attributes| assert_equal({key => '<omitted: media>'}, export_copy(attributes).attributes) }
    copy = export_copy({'doc' => A::Codec.generate({key => note})})
    assert_equal({key => '<omitted: media>'}, A::Codec.parse(copy.attributes.fetch('doc')))
  end

  # A credential is hidden when it is captured, so the SDK's length limit cuts the text without it.
  def test_a_long_credential_is_hidden_before_the_sdk_value_limit
    prefix = 'Order for Bartholomew Fitzgerald shipped. cfg password'
    captured = P.scrub_attributes({'output.value' => prefix + EQ + 'q' * 1200})
    assert_equal({'output.value' => prefix + EQ + R}, captured)
    provider = OpenTelemetry::SDK::Trace::TracerProvider.new
    provider.span_limits = OpenTelemetry::SDK::Trace::SpanLimits.new(attribute_length_limit: 1000)
    span = provider.tracer('scope').start_span('span', attributes: captured.dup)
    span.finish
    copy = P.snapshot(span.to_span_data, A::ExportResource.new({}), A::Config.new({}, env: {}))
    assert_equal prefix + EQ + R, copy.attributes['output.value']
  end

  # The tracestate is exported member by member: a member that is no longer valid under the W3C grammar is dropped.
  def test_a_credential_in_a_tracestate_member
    kept = P.state(OpenTelemetry::Trace::Tracestate.from_string('vendor=password' + EQ + V), [], P::Budget.new)
    assert_equal 'vendor=password' + EQ + R, kept
    assert_equal 'other=1,vendor=password' + EQ + R, P.emit_state('other=1,' + kept)
    assert_equal 'other=1', P.emit_state('other=1,vendor=' + 'a' * 260 + BS)
  end

  # The specification reads blanks as every Unicode blank and letters as ASCII.
  def test_value_shapes_read_whitespace_boundaries_and_case_as_the_spec
    assert_equal R, prose("Bearer \u001cabcdefgh1234")
    assert_equal R, prose("Basic \u3000abcdefgh1234")
    assert_equal "q #{R}", prose("q Bearer \u001d--password")
    assert_equal "#{R}\u0130tail", prose("Bearer abcdefgh12\u0130tail")
    assert_equal "\u0301#{R}", prose("\u0301sk-" + 'a' * 26)
    assert_equal "\u00e9#{R}", prose("\u00e9sk-" + 'a' * 26)
  end

  def test_magic_bytes_ignore_the_unused_low_bits_of_the_last_character
    assert_equal '?a=<omitted: 6 base64 chars> x', framed('?a=T2dnUx x')
    # The eleven bits of an MP3 frame, but too short for that signature (min_chars).
    assert_equal '?a=/// x', framed('?a=/// x')
    assert_equal '<omitted: 22 base64 chars>', framed('iVBORw0KGgoiVBORw0KGgo', 'x')
  end

  def test_an_attribute_name_past_the_depth_budget_replaces_only_that_attribute
    deep = (['a'] * 33).join('.')
    assert_equal({'llm.model_name' => 'gpt', 'input.value' => 'hi', deep => R},
                 P.scrub_attributes({'llm.model_name' => 'gpt', 'input.value' => 'hi', deep => 'v'}))
  end

  # Known secrets that overlap are one placeholder, and what stands around them stays.
  def test_overlapping_secrets_next_to_a_pair
    secrets = %w[ABCDEFGH12 EFGH12pwd]
    assert_equal "login #{R}=TAILVTAILV keep", P.scrub('login ABCDEFGH12pwd=TAILVTAILV keep', secrets, nil, 0, P::Budget.new, false, false, {}, false)
    assert_equal "login #{R} pwd=#{R} keep", P.clean_string("login ABCDEFGH12 pwd=#{V} keep", ['ABCDEFGH12'], P::Budget.new, false)
  end

  # JSON with other text after it is text: only its credentials are hidden, and the other attributes of the span stay.
  def test_json_followed_by_text_is_read_as_text
    ["{} password=#{V} tail", "[1] token: Zq7Rt5Yp2Lm9Kd4X", "{\"a\":1} trailing password=#{V}", "{\"password\":\"x\"} secret: Zq7Rt5Yp2Lm9Kd4X"].each do |value|
      exported = P.scrub_attributes({'output.value' => value, 'gen_ai.usage.input_tokens' => 3})
      assert_equal({'output.value' => value.sub(V, R).sub('Zq7Rt5Yp2Lm9Kd4X', R).sub('"x"', "\"#{R}\""), 'gen_ai.usage.input_tokens' => 3}, exported)
    end
  end
end
