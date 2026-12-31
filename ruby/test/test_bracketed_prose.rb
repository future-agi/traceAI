# frozen_string_literal: true
require_relative 'test_wire'

# Text of a user or a model that starts with a bracket and is no JSON.
class BracketedProseTest < Minitest::Test
  SECRET = 'Zq81LmOpaqueValue77Rt'
  PROSE = ['[1] Paris', '[1, 2] Paris is "big"', '[1] "Paris" is a book', '[ ] "Paris"', "[x] done\n[ ] open", "[[ ## answer ## ]]\nParis\n\n[[ ## completed ## ]]",
           '[Paris](https://example.com)', '[1] {name} lives in Paris', ' [note] Paris', '[true north] Paris', '[- 1 -] Paris'].freeze

  def chat(question, answer)
    FixtureHarness.run(
      'request' => {'method' => 'POST', 'url' => 'https://api.openai.com/v1/chat/completions', 'headers' => {'content-type' => 'application/json'},
                    'json' => {'model' => 'm', 'messages' => [{'role' => 'user', 'content' => question}]}},
      'response' => {'status' => 200, 'headers' => {'content-type' => 'application/json'},
                     'json' => {'id' => 'c', 'model' => 'm', 'choices' => [{'index' => 0, 'message' => {'role' => 'assistant', 'content' => answer}, 'finish_reason' => 'stop'}]}}
    ).attributes
  end

  def scrub(text) = TraceAI::Auto::Privacy.scrub(text)

  def test_question_and_answer_are_recorded
    PROSE.each do |text|
      [[text, 'Rome'], ['Where?', text]].each do |question, answer|
        attributes = chat(question, answer)
        assert_equal question, attributes['gen_ai.input.messages.0.message.content']
        assert_equal answer, attributes['gen_ai.output.messages.0.message.content']
      end
    end
  end

  def test_credentials_are_replaced_as_behind_a_word
    ["[x] api_key: #{SECRET}", "[1] password=#{SECRET}", "[api_key=#{SECRET}]", "[api_key: \"#{SECRET}\"]",
     "[x] {\"api_key\": \"#{SECRET}\"}", "[1] {'password': '#{SECRET}'}", "[1] Authorization: Bearer #{SECRET}",
     "[x] sk-proj-#{SECRET}#{SECRET}"].each do |text|
      cleaned = scrub(text)
      refute_includes cleaned, SECRET, text
      assert_equal scrub("Note: #{text}"), "Note: #{cleaned}"
    end
  end

  def test_json_that_is_cut_or_broken_is_not_prose
    ["{\"api_key\":\"#{SECRET}\"", "[{\"password\":\"#{SECRET}\"", "[1, {\"a\": \"#{SECRET}\" oops}]", "{'api_key': '#{SECRET}'}",
     "[(\"api_key\", \"#{SECRET}\")]", "[\\\"api_key\\\", \\\"#{SECRET}\\\"]", "{:api_key=>\"#{SECRET}\"}", "[{:api_key=>\"#{SECRET}\"}]",
     "[[:api_key, \"#{SECRET}\"]]", '{partial JSON', '[0.1, 0.2, 0.3', '[' * 80].each do |text|
      assert_raises(TraceAI::Auto::Codec::ParserError, text) { scrub(text) }
    end
  end

  def test_json_is_read_as_json
    assert_equal "{\"api_key\":\"#{TraceAI::Auto::Privacy::REDACTED}\"}", scrub("{\"api_key\":\"#{SECRET}\"}")
    ['[1, 2.5e3, -4, true, false, null]', '[]', '{}', '[["Paris"]]'].each { |text| assert_equal text, scrub(text) }
  end

  def test_the_time_grows_with_the_length_only
    ['[' * 200_000 + 'x', '[' + '1,' * 100_000 + 'x', '[' + ' ' * 200_000 + 'x', '[' + '-' * 200_000].each do |text|
      Timeout.timeout(5) { TraceAI::Auto::Privacy::BRACKETED_PROSE.match?(text) }
    end
  end
end
