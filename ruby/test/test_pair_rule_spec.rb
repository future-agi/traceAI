# frozen_string_literal: true
require 'json'
require_relative 'test_helper'
require_relative '../lib/traceai/auto/agent'
require_relative '../lib/traceai/auto/privacy'
require_relative '../lib/traceai/auto/export'

# The shared privacy spec v4 rules, one focused test per rule group. Every
# expected text below is what spec/auto-instrumentation/generate_privacy_fixtures.py
# (class Reference) exports for the same input at the same site.
class PairRuleSpecTest < Minitest::Test
  P = TraceAI::Auto::Privacy
  R = '<redacted>'
  V = 'SYNTHETIC_PRIVATE_20261030'

  # The export entry: the BASE walk (P.scrub), then the emit step (P.emit), which sweeps each exported string.
  def prose(value, secrets = []) = P.export_value(value, secrets, nil, 0, P::Budget.new, false, false, {}, false)
  def framed(value, path = nil) = P.export_value(value, [], path)

  def test_group_1_pair_rule_replaces_credential_pairs_to_the_true_value_end
    assert_equal "connect with password=#{R}", prose("connect with password=#{V} and more")
    assert_equal "login password: #{R}, model=keep", prose('login password: SYNTHETIC PRIVATE, model=keep')
    # A placeholder already in the value is no exception: the value still runs to its end.
    assert_equal "api_key=#{R}", prose("api_key=#{R}SYNTHETIC_TAIL next")
    assert_equal "dbPass=#{R}", prose("dbPass=#{V} rest")
  end

  def test_group_2_whole_url_values_read_the_pair_rule_outside_catalog_spans
    assert_equal "https://example.invalid/a?model=keep,password=#{R}", framed("https://example.invalid/a?model=keep,password=#{V}")
    assert_equal "https://example.invalid/a?token=#{R}&model=keep", framed("https://example.invalid/a?token=#{V}&model=keep")
  end

  def test_group_3_url_catalog_reads_fragments_second_question_marks_and_path_segments
    assert_equal "https://example.invalid/a#password=#{R}&view=1", framed("https://example.invalid/a#password=#{V}&view=1")
    assert_equal "https://example.invalid/a?next=/b?password=#{R}", framed("https://example.invalid/a?next=/b?password=#{V}")
    assert_equal "https://example.invalid/password=#{R}/next", framed("https://example.invalid/password=#{V}/next")
    assert_equal "https://example.invalid/password%3D#{R}/next", framed("https://example.invalid/password%3D#{V}/next")
    assert_equal "see https://example.invalid/a#password=#{R}", prose("see https://example.invalid/a#password=#{V}&view=1 then")
  end

  def test_group_4_vocabulary_words_are_credential_names_at_every_site
    assert_equal R, framed(V, 'db.pwd')
    assert_equal "https://example.invalid/a?pin=#{R}&model=keep", framed("https://example.invalid/a?pin=#{V}&model=keep")
    assert_equal({'user-pin' => R, 'model' => 'keep'}, framed({'user-pin' => V, 'model' => 'keep'}))
    assert P.credential?('dbPass')
    refute P.credential?('spinner')
  end

  def test_group_5_json_quoted_names_follow_the_three_value_cases
    assert_equal %(text "password": "#{R}", "model": "keep"), prose(%(text "password": "SYNTHETIC", "model": "keep"))
    assert_equal %(text "password": "#{R}", "model": "keep"), prose(%(text "password": 12345, "model": "keep"))
    assert_equal %(text "password": "#{R}"), prose(%(text "password": {"a": 1}, "model": "keep"))
    assert_equal "text 'password': '#{R}'", prose("text 'password': SYNTHETIC PRIVATE VALUE")
  end

  def test_group_6_map_keys_take_the_export_text_rules_and_collisions_keep_one_key
    assert_equal({"https://example.invalid/a?token=#{R}" => R}, framed({"https://example.invalid/a?token=#{V}" => 'keep'}))
    assert_equal({"a?token=#{R}" => R, 'model' => 'keep'},
                 framed({'a?token=SYNTHETIC_ONE_20261030' => 'one', 'a?token=SYNTHETIC_TWO_20261030' => 'two', 'model' => 'keep'}))
  end

  def test_group_7_depth_budget_exports_the_whole_value_as_the_placeholder
    deep = ('a'..'z').to_a.join('.') + '.aa.bb.cc.dd.ee.ff.gg'
    assert_equal R, framed('keep', deep)
    assert_equal R, prose("x #{deep}=1 y")
  end

  def test_group_8_bounded_names_fail_closed
    long = 'a' * 135
    assert_equal "keep #{long}=#{R}", prose("keep #{long}=SYNTHETIC tail")
    marks = 'x?a?b?c?d?e?f?g?h?i'
    assert_equal "https://example.invalid/a?q=#{marks}=#{R}", framed("https://example.invalid/a?q=#{marks}=#{V}")
  end

  def test_group_9_adversarial_text_is_read_in_linear_time
    unit = "--token\nv "
    value = (unit * (1_600_000 / unit.length + 1))[0, 1_600_000]
    started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    out = P.pair_rule(value)
    elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - started
    refute_equal value, out
    refute_includes out, "\nv "
    assert_operator elapsed, :<, 30.0, "pair rule over 1.6M characters took #{elapsed.round(2)}s"
  end

  # The export of 1.6M characters of adversarial prose (many '?', '=', long names, quoted names, --name words and URLs)
  # finishes within EXPORT_BOUND seconds per input. Measured on the development VM: at most about 6s (see the RESULTS note).
  EXPORT_BOUND = 30.0
  def test_adversarial_exports_of_1_6m_characters_stay_within_the_bound
    {
      'question-capped' => '?' * 8 + 'x' * 120 + '=', 'question-pad' => '?' + 'x' * 126 + '=',
      'long-names' => 'n' * 127 + '=v&', 'quoted-eq-control' => '"model"=v ', 'encoded-quoted' => '"model"%20\\n: "keep", ',
      'lb-escapes' => "--token\n" + '%41' * 40 + '=v ', 'word-separators' => '--token a=b:c%3Dd ',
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

  def test_group_10_name_to_separator_gaps
    assert_equal "password  =#{R}", prose("password  =#{V} keep")
    assert_equal "password\t=#{R}", prose("password\t=#{V} keep")
    assert_equal "password%20=#{R}", prose("password%20=#{V} keep")
    assert_equal "model         =#{R}", prose('model         =keep')
  end

  def test_group_11_and_12_encoded_separators_and_escaped_name_read_back
    assert_equal "password%3D#{R}", prose("password%3D#{V} keep")
    assert_equal "user%5Bpassword%5D=#{R}", prose("user%5Bpassword%5D=#{V} keep")
  end

  def test_group_13_dashed_names_and_line_breaks
    assert_equal "run --password #{R} --model keep", prose("run --password #{V} --model keep")
    assert_equal "run --password\n#{R} keep", prose("run --password\n#{V} keep")
    assert_equal "run --password\n\nkeep this", prose("run --password\n\nkeep this")
    assert_equal "run -password #{R} keep", prose("run -password #{V} keep")
    assert_equal 'run -p keep', prose('run -p keep')
    assert_equal "run --password :#{R}", prose('run --password ://SYNTHETIC_PRIVATE keep')
  end

  def test_group_14_quoted_names_with_equals
    assert_equal %("password"=#{R}), prose(%("password"=#{V} keep))
    assert_equal "'password'%3D#{R}", prose("'password'%3D#{V} keep")
    assert_equal "&quot;password&quot;=#{R}", prose("&quot;password&quot;=#{V} keep")
  end

  # a JSON-escaped '=' or ':' in prose (a backslash run, at any depth, and u003d, u003D, u003a or u003A) is a pair
  # separator: one pass hides the value. These are the spec's shared rows pair-rule-escaped-sep-*, each at the prose site (-prose)
  # and as the "message" of a response body (-json). The texts are built from a backslash constant and plain text; the
  # controls keep their input.
  BS = '\\'
  NL = 10.chr
  ESC = BS + '"'
  EQ = BS + 'u003d'
  EQ_UPPER = BS + 'u003D'
  CO = BS + 'u003a'
  CO_UPPER = BS + 'u003A'
  ESCAPED_SEP_ROWS = [
    ['quoted-equals', 'cfg ' + ESC + 'password' + EQ + '" TAILV', 'cfg ' + ESC + 'password' + EQ + R],
    ['quoted-equals-upper', 'cfg ' + ESC + 'password' + EQ_UPPER + '" TAILV', 'cfg ' + ESC + 'password' + EQ_UPPER + R],
    ['quoted-colon', 'log ' + ESC + 'note token' + CO + '" TAILV', 'log ' + ESC + 'note token' + CO + R],
    ['quoted-colon-upper', 'log ' + ESC + 'note token' + CO_UPPER + '" TAILV', 'log ' + ESC + 'note token' + CO_UPPER + R],
    ['bare-equals', 'log password' + EQ + 'TAILV then more', 'log password' + EQ + R],
    ['bare-colon', 'log api_key' + CO + ' TAILV then more', 'log api_key' + CO + ' ' + R],
    ['double-backslash', 'log password' + BS + EQ + 'TAILV then more', 'log password' + BS + EQ + R],
    ['value-end', 'log token' + EQ + 'TAILV, model=keep', 'log token' + EQ + R + ', model=keep'],
    ['list-header', 'log cookie' + CO + ' a=1; b=TAILX' + NL + 'then more', 'log cookie' + CO + ' ' + R + NL + 'then more'],
    ['quoted-name', 'log ' + ESC + 'password' + ESC + EQ + 'TAILV then more', 'log ' + ESC + 'password' + ESC + EQ + R],
    ['json-in-json', '{"m":"cfg ' + BS * 3 + '"password' + BS * 2 + 'u003d' + BS + '" TAILV"}',
     '{"m":"cfg ' + BS * 3 + '"password' + BS * 2 + 'u003d' + R + '"}'],
    ['fragment', 'x ' + ESC + 'pre ' + ESC + ' token' + BS + EQ + ESC + 'TAILV end', 'x ' + ESC + 'pre ' + ESC + ' token' + BS + EQ + R],
    ['control-name', 'log model' + EQ + 'keep then more', 'log model' + EQ + 'keep then more'],
    ['control-other-escape', 'log password' + BS + 'u003bTAILV then more', 'log password' + BS + 'u003bTAILV then more'],
    ['control-quoted-model', 'cfg ' + ESC + 'model' + EQ + '" keep', 'cfg ' + ESC + 'model' + EQ + '" keep']
  ].freeze

  # The response_body site of the fixture runner (test_privacy_catalog.rb): framed, path '', through the export entry.
  def body(value) = P.export_value(value, [], '', 0, P::Budget.new, false, false, {}, true)

  def test_escaped_sep_escaped_json_separators_hide_the_value_in_one_pass
    ESCAPED_SEP_ROWS.each do |label, text, clean|
      [[:prose, text, clean], [:json, {'message' => text}, {'message' => clean}]].each do |site, value, expected|
        name = "pair-rule-escaped-sep-#{label}-#{site}"
        actual = site == :prose ? prose(value) : body(value)
        assert_equal expected, actual, name
        again = site == :prose ? prose(actual) : body(actual)
        assert_equal actual, again, "#{name}: not idempotent"
        refute_includes actual.to_s, 'TAIL', name unless label.start_with?('control-')
      end
    end
  end

  # The sweep runs after the base pass, over its output, so it never hides less than the base pass: a base pair whose value
  # runs past where an escaped pair's value would stop stays hidden whole. The pair rule itself is the base pass alone.
  def test_escaped_sep_sweep_never_hides_less_than_the_base_pass
    text = 'password' + EQ + ' abc token="x, user=y q" more'
    base = P.pair_pass(text, [], false)
    assert_equal base, P.pair_rule(text)
    out = P.sweep(P.pair_rule(text))
    ['x, user', 'y q', 'more'].each do |part|
      refute_includes base, part
      refute_includes out, part
    end
    refute_includes out, 'abc'
  end

  # Media admission reads the data URI's omission marker before the sweep and replaces the whole attribute, including its prose.
  # The sweep stops before the marker so it neither removes nor splits it.
  def test_escaped_sep_sweep_keeps_an_omission_marker_so_media_admission_still_fires
    value = 'order 4471 shipped to Bob Smith password' + EQ + ' data:image/png;base64,iVBORw0KGgo='
    admission = P.media_admission({'app.note' => value})
    assert admission.omitted['app.note'], 'the attribute is admitted as media, as at base'
    assert_equal '<omitted: media>', P.admitted_attributes({'app.note' => value}, admission)['app.note']
    cleaned = P.clean_string(value, [], P::Budget.new, false)
    assert_includes cleaned, '<omitted:'
    refute_includes cleaned, 'iVBOR'
    # At the sweep: a value that starts at a marker writes nothing; one that reaches a marker stops right before it.
    marked = 'password' + EQ + ' <omitted: 12 base64 chars>'
    assert_equal marked, P.sweep(marked)
    reaching = P.sweep('password' + EQ + ' abc <omitted: 12 base64 chars> tail')
    assert_equal 'password' + EQ + ' ' + R + '<omitted: 12 base64 chars> tail', reaching
    assert_equal reaching, P.sweep(reaching)
  end

  # The sweep has no stop at the placeholder. A value after an escaped separator that starts with or
  # runs into '<redacted>' (from a known secret or a value shape) is replaced to its end, the placeholder with it, as the
  # reference does.
  def test_escaped_sep_sweep_value_that_starts_at_a_placeholder_is_replaced_to_its_end
    assert_equal 'log password' + EQ + R, P.sweep('log password' + EQ + R + ' tail')
    assert_equal 'log password' + EQ + R, P.sweep('log password' + EQ + R)
    # Through a real export: the sk- value shape first writes the placeholder, then the sweep reads past it.
    exported = prose('log password' + EQ + ' sk-' + 'a' * 24 + ' SECRETTAIL more')
    assert_equal 'log password' + EQ + ' ' + R, exported
    assert_equal exported, prose(exported)
    # A known secret that starts the value gives the same text.
    known = prose('log password' + EQ + ' KNOWNSECRET123 SECRETTAIL more', ['KNOWNSECRET123'])
    assert_equal 'log password' + EQ + ' ' + R, known
  end

  # When the base pass leaves the JSON intact, the raw spelling preserves the word boundary after the AWS key ID
  # and the punctuation in a secret that spans two members. The sweep then hides the escaped pair in leaf b.
  def test_escaped_sep_sweep_after_secrets_and_shapes_on_raw_json_text
    key_id_json = '{"a": "AKIAIOSFODNN7EXAMPLE' + BS + 'u00e9", "b": "log password' + BS * 2 + 'u003dTAILV"}'
    out_a = P.export_value(key_id_json, [], 'note')
    refute_includes out_a, 'AKIAIOSFODNN7EXAMPLE'
    refute_includes out_a, 'TAILV'
    assert_equal %w[a b], JSON.parse(out_a).keys
    assert_equal out_a, P.export_value(out_a, [], 'note')
    secret = 'SEC12345", "y": "RET67890'
    cross_member_json = '{"b": "log password' + BS * 2 + 'u003dX", "x": "SEC12345", "y": "RET67890"}'
    out_b = P.export_value(cross_member_json, [secret], 'note')
    refute_includes out_b, 'SEC12345'
    refute_includes out_b, 'RET67890'
    refute_includes out_b, 'u003dX'
    JSON.parse(out_b)
    assert_equal out_b, P.export_value(out_b, [secret], 'note')
  end

  # The document sweep: a value stops at the close quote of the JSON string it lies in, an object key is never written, and
  # the output is valid JSON with the same keys; a second sweep changes nothing.
  def test_escaped_sep_document_sweep_stays_inside_one_json_string
    member = '{"m":"log password' + BS * 2 + 'u003dTAILV","n":"keep"}'
    swept = P.sweep(member, true)
    assert_equal '{"m":"log password' + BS * 2 + 'u003d' + R + '","n":"keep"}', swept
    assert_equal %w[m n], JSON.parse(swept).keys
    assert_equal swept, P.sweep(swept, true)
    key = '{"a":"x","password' + BS * 2 + 'u003dK":1}'
    assert_equal key, P.sweep(key, true)
    started = '{"m":"password' + BS * 2 + 'u003d<omitted: 12 base64 chars>"}'
    assert_equal started, P.sweep(started, true)
  end

  def test_escaped_sep_sweep_is_linear_in_backslash_runs_and_escaped_pairs
    {
      'runs' => 'a' + BS * 3 + 'u003d ', 'long-run' => BS * 4096 + 'u003b ', 'pairs' => 'token' + EQ + 'v, ',
      'quoted' => ESC + 'password' + ESC + EQ + 'v '
    }.each do |label, unit|
      value = (unit * (1_600_000 / unit.length + 1))[0, 1_600_000]
      [false, true].each do |document|
        started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
        out = P.sweep(value, document)
        elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - started
        assert_kind_of String, out, label
        assert_operator elapsed, :<, 30.0, "#{label} (document #{document}): sweep over 1.6M characters took #{elapsed.round(2)}s"
      end
    end
  end

  # The export sweeps once, at emit time, after all export decisions.

  A = TraceAI::Auto

  def sdk_record(attributes)
    provider = OpenTelemetry::SDK::Trace::TracerProvider.new
    span = provider.tracer('scope', 'version').start_span('span')
    span.finish
    record = span.to_span_data
    record.attributes = attributes
    record
  end

  def export_copy(attributes) = P.snapshot(sdk_record(attributes), A::ExportResource.new({}), A::Config.new({}, env: {}))

  # Capture preserves the raw key so the export sees its '.audio' suffix and omits the media value.
  # Only then does the emit step sweep the exported map key.
  def test_escaped_sep_capture_keeps_base_keys_and_the_export_decides_media_on_them
    key = 'z' * 140 + EQ + '.audio'
    note = 'call notes for Tuesday'
    captured = P.scrub_attributes({key => note})
    assert_equal({key => '<omitted: media>'}, captured, 'capture is BASE: no swept key')
    swept_key = 'z' * 140 + EQ + R
    [{key => note}, captured].each do |attributes|
      copy = export_copy(attributes)
      assert_equal({swept_key => '<omitted: media>'}, copy.attributes)
      refute_includes A::Codec.generate(copy.attributes), 'Tuesday'
    end
    document = A::Codec.generate({key => note})
    copy = export_copy({'doc' => document})
    assert_equal({key => '<omitted: media>'}, A::Codec.parse(copy.attributes.fetch('doc')),
                 'the document sweep preserves the JSON key after the media decision')
  end

  # Capture keeps the unswept text so the SDK applies its length limit and truncated_attributes? detects the cut.
  # Sweeping before storage would shorten the text enough to bypass the limit.
  def test_escaped_sep_capture_keeps_base_length_so_the_sdk_value_limit_reads_base_text
    prefix = 'Order for Bartholomew Fitzgerald shipped. cfg password'
    text = prefix + EQ + 'q' * 1200
    assert_equal 1260, text.length
    captured = P.scrub_attributes({'output.value' => text})
    assert_equal text, captured['output.value'], 'capture is BASE: the text keeps its length (over a 1000 limit)'
    provider = OpenTelemetry::SDK::Trace::TracerProvider.new
    provider.span_limits = OpenTelemetry::SDK::Trace::SpanLimits.new(attribute_length_limit: 1000)
    span = provider.tracer('scope').start_span('span', attributes: captured.dup)
    span.finish
    record = span.to_span_data
    refute_equal text, record.attributes['output.value']
    assert P.truncated_attributes?(record.attributes), 'the SDK cut leaves lossy evidence'
    copy = P.snapshot(record, A::ExportResource.new({}), A::Config.new({}, env: {}))
    assert_equal '<omitted: media>', copy.attributes['output.value']
    # Without a limit there is no lossy evidence; only the pair is hidden.
    exported = P.export_value({'output.value' => text}, [], nil, 0, P::Budget.new, attributes: true)
    assert_equal({'output.value' => prefix + EQ + R}, exported)
    assert_equal exported, P.export_value(exported, [], nil, 0, P::Budget.new, attributes: true)
  end

  # The emit step over a tracestate: a member is judged by the W3C member grammar on BASE's text first. Here BASE's pair rule
  # grows each 'password:x' (5 x 9 characters) past the 256-character value limit, so the SDK drops the member at BASE; the
  # swept member would be short enough to pass, so it must be dropped too. A member BASE exports keeps its key.
  def test_escaped_sep_tracestate_member_validity_is_read_on_base_text_first
    value = 'token' + EQ + 'ab cd ' * 30 + ' password:x' * 5
    assert_equal 246, value.length
    base = P.state(OpenTelemetry::Trace::Tracestate.from_string('vendor=' + value), [], P::Budget.new)
    base_value = base.delete_prefix('vendor=')
    assert_equal 291, base_value.length
    refute_match P::TRACESTATE_VALUE, base_value
    assert_equal '', P.emit_state(base)
    kept = P.state(OpenTelemetry::Trace::Tracestate.from_string('vendor=token' + EQ + 'abc'), [], P::Budget.new)
    assert_equal 'vendor=token' + EQ + 'abc', kept
    assert_equal 'vendor=token' + EQ + R, P.emit_state(kept)
    assert_equal 'other=1,vendor=token' + EQ + R, P.emit_state('other=1,' + kept)
    # BASE-valid, but replacing a one-character value grows it beyond 256.
    expanding = 'a' * 243 + ' token' + EQ + 'X'
    assert_equal 256, expanding.length
    assert_equal 'other=1', P.emit_state('other=1,vendor=' + expanding)
  end

  # The sweep bounds each value before scanning it. Count the span each pair_value_end call may read (limit - start):
  # on 200k-character inputs the total stays within twice the input length. Scanning the whole remaining suffix for
  # each pair instead takes about L^2/40 characters of work on these inputs.
  module ValueEndProbe
    def pair_value_end(t, start, limit = t.length)
      if (probe = Thread.current[:escaped_sep_value_end_probe])
        # Every non-skipped value in this corpus is exactly one character.
        # Fail before doing an accidental whole-suffix scan, not on a timer.
        raise Minitest::Assertion, "unbounded value reader at #{start} (limit #{limit})" unless limit == start + 1
        probe[0] += 1
        probe[1] += limit - start
      end
      super
    end
  end
  P.singleton_class.prepend(ValueEndProbe)

  def probed
    Thread.current[:escaped_sep_value_end_probe] = [0, 0]
    out = yield
    [out, Thread.current[:escaped_sep_value_end_probe]]
  ensure
    Thread.current[:escaped_sep_value_end_probe] = nil
  end

  def test_escaped_sep_sweep_reads_each_value_end_up_to_its_bound_only
    size = 200_000
    repeat = ->(unit) { unit * (size / unit.length) }
    started_at_marker = repeat.call('token' + EQ + '<omitted ')
    cut_unit = 'token' + EQ + 'X<omitted '
    cut_at_marker = repeat.call(cut_unit)
    document = '{"m":"' + repeat.call('token' + BS * 2 + 'u003d<omitted ') + '"}'
    members = (0...(size / 24)).map { |index| '"a' + index.to_s + '":"token' + BS * 2 + 'u003dx"' }
    short_strings = '{' + members.join(',') + '}'
    [[started_at_marker, false], [cut_at_marker, false], [document, true], [short_strings, true]].each do |text, as_document|
      out, (calls, scanned) = probed { P.sweep(text, as_document) }
      assert_operator scanned, :<=, 2 * text.length, "value-end reads scanned #{scanned} characters over #{calls} calls"
      assert_equal out, P.sweep(out, as_document)
    end
    out, (calls, _) = probed { P.sweep(started_at_marker) }
    assert_equal started_at_marker, out
    assert_equal 0, calls, 'a value that starts at a marker is not read'
    assert_equal ('token' + EQ + R + '<omitted ') * (size / cut_unit.length), P.sweep(cut_at_marker)
    assert_equal document, P.sweep(document, true)
    swept = P.sweep(short_strings, true)
    assert_equal members.length, JSON.parse(swept).size
    refute_includes swept, 'u003dx'
  end

  # The spec's patterns read `\s`, `\b` and case-insensitive letters as Python does over str.
  def test_value_shapes_read_whitespace_boundaries_and_case_as_the_spec
    assert_equal R, prose("Bearer \u001cabcdefgh1234")
    assert_equal R, prose("Basic \u3000abcdefgh1234")
    assert_equal "q #{R}", prose("q Bearer \u001d--password")
    assert_equal R, prose("Bearer abcdefgh12\u0130tail")
    assert_equal "\u0301#{R}", prose("\u0301sk-" + 'a' * 26)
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

  # Known secrets are applied one at a time, longest first, before the pair rule, as the spec's reference does: the
  # pair rule reads the name a secret's placeholder leaves beside it ('pwd', so the value is replaced). The rest of the
  # second secret ('pwd') is closed beside the placeholder only after the pair rule.
  def test_overlapping_secrets_next_to_a_credential_name_leave_the_name_to_the_pair_rule
    secrets = %w[ABCDEFGH12 EFGH12pwd]
    assert_equal "login #{R}=#{R}", P.scrub('login ABCDEFGH12pwd=TAILVTAILV keep', secrets, nil, 0, P::Budget.new, false, false, {}, false)
    assert_equal "https://h.example/p?q=#{R}=#{R}", P.scrub('https://h.example/p?q=ABCDEFGH12pwd=TAILVTAILV', secrets)
    assert_equal "login #{R}pwd=#{R}", P.clean_string('login ABCDEFGH12pwd=TAILVTAILV keep', ['ABCDEFGH12'], P::Budget.new, false)
  end

  # Structured JSON is one JSON value with only whitespace after it; with any other trailing text the value is not
  # exported (the malformed-JSON rule fails closed), so no marker reaches an export.
  def test_json_followed_by_text_exports_no_marker
    ['{} password=TAILV tail', '[1] token: TAILV', '{"a":1} trailing password=TAILV', '{"a":"x"} password=TAILV',
     '{}api_keydata:TAILVTAILV'].each do |value|
      exported = P.scrub_attributes({'output.value' => value, 'gen_ai.usage.input_tokens' => 3})
      refute_includes exported.to_s, 'TAILV', value
      assert_equal 3, exported['gen_ai.usage.input_tokens'], value
    end
  end
end
