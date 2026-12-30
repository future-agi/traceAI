# frozen_string_literal: true
require_relative 'codec'
require_relative 'secrets'
require_relative 'privacy_catalog'
require_relative 'credential_text'
require_relative 'projection'
require_relative 'sampling'
module TraceAI
  module Auto
    module Privacy
      INVOCATION_FAMILIES = %w[gen_ai.request anthropic.request anthropic.thinking].freeze
      REQUEST_IDENTITY_KEYS = %w[gen_ai.request.model gen_ai.request.stream anthropic.request.id].freeze
      # Raw input and raw output (and their children) are withheld while any
      # content hide setting is on, whichever one it is.
      RAW_CONTENT_SWITCHES = %w[hide_inputs hide_outputs hide_input_messages hide_output_messages hide_input_text hide_output_text
                                hide_input_images hide_embedding_vectors hide_llm_invocation_parameters].freeze
      # A tool call's identity is not content; its arguments belong to the input
      # side and its result to the output side.
      TOOL_IDENTITY_KEYS = %w[gen_ai.tool.name gen_ai.tool.call.id gen_ai.tool.type].freeze
      TOOL_ARGUMENT_SWITCHES = %w[hide_inputs hide_input_text hide_input_messages].freeze
      TOOL_RESULT_SWITCHES = %w[hide_outputs hide_output_text hide_output_messages].freeze
      SESSION_ID = 'session.id'
      IDENTIFIERS = [SESSION_ID, 'user.id', 'gen_ai.conversation.id', 'conversation.id'].freeze
      # Unlike other protected families, usage permits application-defined suffixes.
      # Only these literal schema keys are recoverable without a working registry.
      FALLBACK_USAGE_KEYS = %w[input_tokens output_tokens total_tokens provider_total_tokens
                               cache_read_tokens cache_write_tokens output_tokens.reasoning
                               input_tokens.audio output_tokens.audio].map { |key| 'gen_ai.usage.' + key }.freeze
      class Budget
        MAX_NODES = CATALOG['limits']['max_nodes']
        def initialize = (@nodes = MAX_NODES; @bytes = CATALOG['limits']['max_text_chars']; @work = 0; @work_spent = false)
        def spend(bytes = 0)
          @nodes -= 1; @bytes -= bytes
          raise Limit if @nodes < 0 || @bytes < 0
        end
        # Matcher work (see MATCH_SPAN_WORK) shared by every value scrubbed with this budget, that is, by one span.
        # The amount is charged before the work it pays for; one that does not fit is refused, and from then on
        # every value of the span is the placeholder.
        def spend_work(amount)
          raise MatchLimit if @work_spent || @work + amount > MATCH_SPAN_WORK
          @work += amount
        rescue MatchLimit
          @work_spent = true
          raise
        end
        def work_spent? = @work_spent
      end
      module_function
      def ivar(value, name) = Object.instance_method(:instance_variable_get).bind_call(value, name)
      def field(value, name) = Struct.instance_method(:[]).bind_call(value, name)
      # Events and links are Structs in some SDK/API releases and plain objects with
      # instance variables in others. Both are read without calling any method the
      # application's object defines.
      def part(value, name)
        if Object.instance_method(:is_a?).bind_call(value, Struct)
          Struct.instance_method(:members).bind_call(value).include?(name) ? field(value, name) : nil
        else
          ivar(value, :"@#{name}")
        end
      end
      def record_member?(value, name)
        Struct.instance_method(:members).bind_call(value).include?(name)
      rescue StandardError
        false
      end
      def safe_string(value)
        Codec.type(value) == String ? value : Codec.type_name(value)
      end
      # Secrets a caller hands in are read as the registry reads them (Config.utf8): invalid bytes become U+FFFD and the
      # valid characters stay, so such a secret still protects the text it was taken from. None is skipped for its bytes.
      # A secret that is a byte slice cutting through a multi-byte character reads as U+FFFD there, which matches less than
      # the valid text around it. So the longest runs of valid characters (8 or more, at most Config::VALID_RUNS_PER_SECRET of
      # them) are secrets of their own as well: a secret never adds an unbounded list.
      def normalize_secrets(secrets)
        strings = secrets.select { |secret| Codec.type(secret) == String }
        strings.flat_map { |secret| [Config.utf8(secret), *valid_runs(secret)] }.select { |secret| secret.length >= 8 }.uniq
      end
      def valid_runs(secret) = Config.valid_runs(secret)
      def secret_list?(secrets) = [Array, NormalizedSecrets].include?(Codec.type(secrets))
      # The secrets of a span, read as above and sorted longest first, built once for the span: the copies it makes are made once,
      # and not again for each of the span's names, values, events and links.
      def normalized_secrets(secrets)
        return secrets if secrets.instance_of?(NormalizedSecrets)
        NormalizedSecrets.new(normalize_secrets(secrets).uniq.sort_by { |secret| [-secret.length, secret] })
      end
      def secrets(headers, configured = [])
        values = configured.select { |v| Codec.type(v) == String }
        headers.each do |k, v|
          next unless Codec.type(k) == String && Codec.type(v) == String && named_credential?(k, v)
          values << v
          values << v.sub(/\A\S+\s+/, '') if leaf(k).end_with?('authorization')
        end
        values.select { |s| s.length >= 8 }.uniq.sort_by { |s| -s.length }
      end
      # Observation is independent of wire-span eligibility. Suppressed requests
      # read only the native headers/URL already in hand, never their bodies.
      # `session_id` is the id the application set for this request
      # (using_session). A header or query value equal to it, or equal to it
      # after the scheme word (Bearer <id>), is correlation data the application
      # chose to export, so it is not learned as a secret.
      def observe_request(headers, url, session_id = nil)
        session_id = nil unless Codec.type(session_id) == String && !session_id.empty?
        headers.each do |name, value|
          next unless Codec.type(name) == String && Codec.type(value) == String
          key = name.downcase
          next unless named_credential?(key, value)
          bare = leaf(key).end_with?('authorization') ? value.sub(/\A\S+\s+/, '') : value
          next if session_id && (value == session_id || bare == session_id)
          Auto.register_secret(value)
          Auto.register_secret(bare) if leaf(key).end_with?('authorization')
        end
        query_parts(url)[2].each do |_, equals, raw_value, name, decoded|
          next if equals.empty? || !learned?(name, decoded)
          next if session_id && (raw_value == session_id || decoded == session_id)
          Auto.register_secret(raw_value)
          Auto.register_secret(decoded)
        end
      end
      # Whether a value of a request is remembered as a secret. Under a word such as pass or pin only a value that is a
      # credential is: an answer in {"pass": "The answer is right."} must not be hidden everywhere after it.
      def learned?(name, value) = SIGNED.include?(normalize(name)) || named_credential?(name, value)
      # Only call for bodies/fields the wire layer has already parsed. Match the
      # codec's larger input bounds, not the export sanitizer's smaller budget:
      # every credential in an accepted body must protect unrelated later spans.
      RAW_DISCOVERY_MAX_BYTES = 16 * 1024 * 1024
      RAW_DISCOVERY_MAX_HITS = 4_194_304
      RAW_DISCOVERY_MAX_KEY_BYTES = 512
      RAW_DISCOVERY_MAX_VALUE_BYTES = 16_384
      RAW_DISCOVERY_SUBTREE_BYTES = 65_536
      RAW_DISCOVERY_SUBTREE_VALUES = 256
      RAW_DISCOVERY_MAX_REGISTRATIONS = 64

      # `session_id` is the session id the application set through the agent
      # for this request (using_session). A body value that is exactly that id
      # is correlation data the application chose to export, so it is not
      # learned as a secret even under a credential-like key such as
      # metadata.session_id. The key itself still gets the name rule on export.
      def observe_body_credentials(value, session_id = nil)
        session_id = nil unless Codec.type(session_id) == String && !session_id.empty?
        observe_credentials(value, nil, 0, [100_000, 64 * 1024 * 1024], session_id)
        true
      rescue Limit
        false
      end

      # B1 fallback: linear, bounded raw-body credential scan for requests whose
      # body could not be parsed within budget (truncated over wire_max_body_bytes,
      # malformed JSON, deep nesting, wide node budget, duplicate keys, form, or text).
      def observe_raw_body_credentials(raw, content_type = '', session_id = nil, offset: 0)
        return if Codec.type(raw) != String || raw.empty?
        offset = offset.to_i
        return if offset.negative? || offset >= raw.bytesize
        mime = Codec.type(content_type) == String ? content_type.split(';', 2).first.to_s.strip.downcase : ''
        return if mime.start_with?('audio/', 'video/', 'image/') || %w[application/octet-stream application/vnd.amazon.eventstream].include?(mime)
        session_id = nil unless Codec.type(session_id) == String && !session_id.empty?

        len = [raw.bytesize - offset, RAW_DISCOVERY_MAX_BYTES].min
        buf = offset.zero? && len == raw.bytesize ? raw.b : raw.byteslice(offset, len).b
        return if buf.nil? || buf.empty?

        state = {
          keys: {},
          has_cr: !buf.byteindex("\r").nil?,
          work_budget: [buf.bytesize * 2, 2 * 1024 * 1024].min,
          registered: 0,
          seen: {},
        }
        scan_raw_colon_pairs(buf, buf.bytesize, session_id, state) if buf.byteindex(':')
        is_form = mime == 'application/x-www-form-urlencoded'
        if state[:registered] < RAW_DISCOVERY_MAX_REGISTRATIONS && state[:work_budget] > 0 && buf.byteindex('=')
          scan_raw_equals_pairs(buf, buf.bytesize, is_form, session_id, state)
        end
        nil
      end

      def raw_key_credential?(key, state, query: false)
        utf8 = key.ascii_only? ? key : key.encode('UTF-8', invalid: :replace, undef: :replace)
        return false if utf8.empty? || utf8.length > RAW_DISCOVERY_MAX_KEY_BYTES
        cache_key = query ? "q:#{utf8}" : utf8
        cached = state[:keys][cache_key]
        return cached unless cached.nil?
        decision = query ? query_credential?(utf8) : credential?(utf8)
        state[:keys][cache_key] = decision if state[:keys].size < 8192
        decision
      end

      def odd_backslashes?(buf, index)
        count = 0
        cursor = index - 1
        while cursor >= 0 && buf.getbyte(cursor) == 92
          count += 1
          cursor -= 1
        end
        count.odd?
      end

      def unescape_json_bytes(raw_b)
        return raw_b.force_encoding('UTF-8').scrub unless raw_b.byteindex('\\')
        out = +''.b
        i = 0
        len = raw_b.bytesize
        while i < len
          bs = raw_b.byteindex('\\', i)
          unless bs
            out << raw_b.byteslice(i, len - i)
            break
          end
          out << raw_b.byteslice(i, bs - i) if bs > i
          decoded, width = Codec.string_escape(raw_b, bs)
          if decoded
            out << decoded.b
            i = bs + width
          else
            out << raw_b.byteslice(bs, 1)
            i = bs + 1
          end
        end
        out.force_encoding('UTF-8').scrub
      end

      def remember_raw_secret(key_str, raw_val, extra_val, session_id, state)
        return if state[:registered] >= RAW_DISCOVERY_MAX_REGISTRATIONS || state[:work_budget] <= 0
        if extra_val.nil?
          return if raw_val.nil? || raw_val.bytesize < 8 || state[:seen].key?(raw_val)
        elsif (raw_val.nil? || raw_val.bytesize < 8 || state[:seen].key?(raw_val)) &&
              (extra_val.bytesize < 8 || state[:seen].key?(extra_val))
          return
        end
        is_auth = key_str.downcase.include?('authorization') && leaf(key_str).end_with?('authorization')
        candidates = extra_val.nil? ? [raw_val] : [raw_val, extra_val]
        candidates.uniq.each do |candidate|
          break if state[:registered] >= RAW_DISCOVERY_MAX_REGISTRATIONS || state[:work_budget] <= 0
          next if candidate.nil? || candidate.empty?
          state[:work_budget] -= candidate.bytesize
          v = candidate.ascii_only? ? candidate : candidate.encode('UTF-8', invalid: :replace, undef: :replace)
          next if v.bytesize < 8 || v == REDACTED || OMISSION.match?(v) || !learned?(key_str, v)
          bare = is_auth ? v.sub(/\A\S+\s+/, '') : v
          next if session_id && (v == session_id || bare == session_id)
          unless state[:seen].key?(v)
            state[:seen][v] = true
            Auto.register_secret(v)
            state[:registered] += 1
          end
          if is_auth && bare != v && bare.bytesize >= 8 && bare != REDACTED && !OMISSION.match?(bare) &&
             !state[:seen].key?(bare) && state[:registered] < RAW_DISCOVERY_MAX_REGISTRATIONS
            state[:seen][bare] = true
            Auto.register_secret(bare)
            state[:registered] += 1
          end
        end
      end

      def find_raw_line_end(buf, start_pos, end_byte, state)
        nl = buf.byteindex("\n", start_pos) || end_byte
        return nl unless state[:has_cr]
        cr = buf.byteindex("\r", start_pos) || end_byte
        nl < cr ? nl : cr
      end

      def raw_unquoted_delim?(byte)
        byte == 44 || byte == 59 || byte == 41 || byte == 93 || byte == 125 || byte == 34 || byte == 39
      end

      def read_raw_unquoted_token(buf, v_start, v_lim, allow_auth_scheme)
        vc = v_start
        while vc < v_lim
          c = buf.getbyte(vc)
          break if raw_space_byte?(c) || raw_unquoted_delim?(c)
          vc += 1
        end
        if allow_auth_scheme && vc > v_start && vc < v_lim
          c = buf.getbyte(vc)
          if c == 32 || c == 9
            next_start = vc
            next_start += 1 while next_start < v_lim && (buf.getbyte(next_start) == 32 || buf.getbyte(next_start) == 9)
            if next_start < v_lim && !raw_unquoted_delim?(buf.getbyte(next_start))
              vc = next_start
              while vc < v_lim
                c2 = buf.getbyte(vc)
                break if raw_space_byte?(c2) || raw_unquoted_delim?(c2)
                vc += 1
              end
            end
          end
        end
        val = vc > v_start ? buf.byteslice(v_start, vc - v_start).force_encoding('UTF-8').scrub : ''
        [val, vc]
      end

      def raw_token_byte?(byte)
        return false unless byte
        (byte >= 97 && byte <= 122) || (byte >= 65 && byte <= 90) || (byte >= 48 && byte <= 57) ||
          byte == 95 || byte == 46 || byte == 45 || byte == 91 || byte == 93 # _ . - [ ]
      end

      def raw_space_byte?(byte)
        byte == 32 || byte == 9 || byte == 13 || byte == 10
      end

      def read_raw_json_string(buf, after_quote, end_byte, escaped_pair, scan_limit = nil)
        val_cap = [after_quote + RAW_DISCOVERY_MAX_VALUE_BYTES, end_byte].min
        limit = scan_limit ? [scan_limit, end_byte].min : val_cap
        cursor = after_quote
        val_end = val_cap
        next_pos = limit
        while cursor < limit
          q = buf.byteindex('"', cursor)
          break unless q && q < limit
          if escaped_pair
            if odd_backslashes?(buf, q)
              val_end = [q - 1, val_cap].min
              next_pos = q + 1
              break
            end
          elsif !odd_backslashes?(buf, q)
            val_end = [q, val_cap].min
            next_pos = q + 1
            break
          end
          cursor = q + 1
        end
        slice_b = val_end > after_quote ? buf.byteslice(after_quote, val_end - after_quote) : ''.b
        raw_str = slice_b.dup.force_encoding('UTF-8').scrub
        if slice_b.byteindex('\\')
          decoded = unescape_json_bytes(slice_b)
          decoded = unescape_json_bytes(decoded.b) if escaped_pair && decoded.b.byteindex('\\')
          [[raw_str, decoded], next_pos]
        else
          [[raw_str, nil], next_pos]
        end
      end

      def scan_raw_json_subtree(buf, open_pos, end_byte, escaped_pair, key_str, session_id, state)
        limit = [open_pos + RAW_DISCOVERY_SUBTREE_BYTES, end_byte].min
        depth = 0
        cursor = open_pos
        values_found = 0
        while cursor < limit && values_found < RAW_DISCOVERY_SUBTREE_VALUES &&
              state[:registered] < RAW_DISCOVERY_MAX_REGISTRATIONS && state[:work_budget] > 0
          b = buf.getbyte(cursor)
          if b == 34 || (escaped_pair && b == 92 && buf.getbyte(cursor + 1) == 34)
            after_q = b == 92 ? cursor + 2 : cursor + 1
            pair, cursor = read_raw_json_string(buf, after_q, limit, escaped_pair, limit)
            state[:work_budget] -= (cursor - after_q + 1)
            peek = cursor
            peek += 1 while peek < limit && raw_space_byte?(buf.getbyte(peek))
            unless buf.getbyte(peek) == 58 # Skip object property names before ':'
              values_found += 1
              remember_raw_secret(key_str, pair[0], pair[1], session_id, state)
            end
          else
            if b == 123 || b == 91 # { or [
              depth += 1
            elsif b == 125 || b == 93 # } or ]
              depth -= 1
              if depth <= 0
                cursor += 1
                break
              end
            end
            cursor += 1
          end
        end
        cursor
      end

      def find_raw_quoted_key(buf, k_end)
        escaped = odd_backslashes?(buf, k_end)
        min_pos = [k_end - RAW_DISCOVERY_MAX_KEY_BYTES, 0].max
        cursor = escaped ? k_end - 2 : k_end - 1
        while cursor >= min_pos
          if buf.getbyte(cursor) == 34
            if escaped
              return [unescape_json_bytes(buf.byteslice(cursor + 1, k_end - 1 - cursor - 1)), true] if odd_backslashes?(buf, cursor)
            elsif !odd_backslashes?(buf, cursor)
              raw_k = buf.byteslice(cursor + 1, k_end - cursor - 1)
              return [unescape_json_bytes(raw_k), false]
            end
          end
          cursor -= 1
        end
        nil
      end

      def scan_raw_colon_pairs(buf, end_byte, session_id, state)
        pos = 0
        hits = 0
        subtree_until = 0
        line_end = -1
        while pos < end_byte && hits < RAW_DISCOVERY_MAX_HITS &&
              state[:registered] < RAW_DISCOVERY_MAX_REGISTRATIONS && state[:work_budget] > 0
          pos = buf.byteindex(':', pos)
          break unless pos
          hits += 1

          k_end = pos - 1
          k_end -= 1 while k_end >= 0 && raw_space_byte?(buf.getbyte(k_end))
          if k_end < 0
            pos += 1 while pos + 1 < end_byte && buf.getbyte(pos + 1) == 58
            pos += 1
            next
          end

          last_b = buf.getbyte(k_end)
          if last_b == 34 # Quoted JSON key
            found = find_raw_quoted_key(buf, k_end)
            if found
              key_str, escaped_pair = found
              if raw_key_credential?(key_str, state)
                v_start = pos + 1
                v_start += 1 while v_start < end_byte && raw_space_byte?(buf.getbyte(v_start))
                vb = buf.getbyte(v_start)
                if vb == 34 || (escaped_pair && vb == 92 && buf.getbyte(v_start + 1) == 34)
                  after_q = vb == 92 ? v_start + 2 : v_start + 1
                  pair, next_pos = read_raw_json_string(buf, after_q, end_byte, escaped_pair)
                  state[:work_budget] -= (next_pos - after_q + 1)
                  remember_raw_secret(key_str, pair[0], pair[1], session_id, state)
                elsif (vb == 91 || vb == 123) && v_start >= subtree_until # '[' or '{'
                  scanned = scan_raw_json_subtree(buf, v_start, end_byte, escaped_pair, key_str, session_id, state)
                  subtree_until = scanned if scanned > subtree_until
                end
              end
            end
          elsif raw_token_byte?(last_b) # Unquoted Header / Key: Value
            k_start = k_end
            k_start -= 1 while k_start.positive? && (k_end - k_start) < RAW_DISCOVERY_MAX_KEY_BYTES && raw_token_byte?(buf.getbyte(k_start - 1))
            prev_b = k_start.positive? ? buf.getbyte(k_start - 1) : nil
            if prev_b.nil? || raw_space_byte?(prev_b) || prev_b == 59 || prev_b == 44 || prev_b == 40 || prev_b == 123
              token = buf.byteslice(k_start, k_end + 1 - k_start).force_encoding('UTF-8').scrub
              if !%w[http https ftp data].include?(token.downcase) && raw_key_credential?(token, state)
                v_start = pos + 1
                v_start += 1 while v_start < end_byte && (buf.getbyte(v_start) == 32 || buf.getbyte(v_start) == 9)
                vb = buf.getbyte(v_start)
                if v_start < end_byte
                  line_end = find_raw_line_end(buf, v_start, end_byte, state) if v_start >= line_end
                  if vb == 34 || vb == 39
                    v_lim = [v_start + 1 + RAW_DISCOVERY_MAX_VALUE_BYTES, line_end].min
                    q = buf.byteindex(vb.chr, v_start + 1)
                    v_cursor = q && q < v_lim ? q : v_lim
                    state[:work_budget] -= (v_cursor - v_start + 1)
                    val = buf.byteslice(v_start + 1, v_cursor - v_start - 1).force_encoding('UTF-8').scrub
                    remember_raw_secret(token, val, nil, session_id, state)
                    pos = v_cursor if v_cursor > pos
                  else
                    v_lim = [v_start + RAW_DISCOVERY_MAX_VALUE_BYTES, line_end].min
                    allow_auth = token.downcase.include?('authorization') && leaf(token).end_with?('authorization')
                    val, v_cursor = read_raw_unquoted_token(buf, v_start, v_lim, allow_auth)
                    state[:work_budget] -= (v_cursor - v_start + 8)
                    remember_raw_secret(token, val, nil, session_id, state)
                    if v_cursor > pos + 1
                      pos = buf.getbyte(v_cursor - 1) == 58 ? v_cursor - 2 : v_cursor - 1
                    end
                  end
                end
              end
            end
          else
            pos += 1 while pos + 1 < end_byte && buf.getbyte(pos + 1) == 58
          end
          pos += 1
        end
      end

      def scan_raw_equals_pairs(buf, end_byte, is_form, session_id, state)
        pos = 0
        hits = 0
        eq_delim = -1
        eq_line_end = -1
        while pos < end_byte && hits < RAW_DISCOVERY_MAX_HITS &&
              state[:registered] < RAW_DISCOVERY_MAX_REGISTRATIONS && state[:work_budget] > 0
          pos = buf.byteindex('=', pos)
          break unless pos
          hits += 1

          k_end = pos - 1
          k_end -= 1 while !is_form && k_end >= 0 && (buf.getbyte(k_end) == 32 || buf.getbyte(k_end) == 9)
          if k_end < 0
            pos += 1
            next
          end

          k_lim = [k_end - RAW_DISCOVERY_MAX_KEY_BYTES, 0].max
          k_start = k_end + 1
          while k_start > k_lim
            b = buf.getbyte(k_start - 1)
            break if b == 38 || b == 63 || b == 35 || b == 59 || b == 44 || b == 34 || b == 39 || b == 40 || raw_space_byte?(b)
            break unless raw_token_byte?(b) || b == 37 || b == 43 # % or +
            k_start -= 1
          end

          if k_start <= k_end
            boundary = k_start.positive? ? buf.getbyte(k_start - 1) : nil
            query_delim = boundary == 63 || boundary == 38 # '?' or '&'
            raw_k = buf.byteslice(k_start, k_end + 1 - k_start).force_encoding('UTF-8').scrub
            decoded_k = (is_form || query_delim || raw_k.include?('%')) ? decode_component(raw_k) : raw_k
            if raw_key_credential?(decoded_k, state, query: query_delim) || (decoded_k != raw_k && raw_key_credential?(raw_k, state, query: query_delim))
              v_start = pos + 1
              v_start += 1 while !is_form && v_start < end_byte && (buf.getbyte(v_start) == 32 || buf.getbyte(v_start) == 9)
              vb = buf.getbyte(v_start)
              if !is_form && (vb == 34 || vb == 39)
                eq_line_end = find_raw_line_end(buf, v_start + 1, end_byte, state) if v_start + 1 >= eq_line_end
                v_lim = [v_start + 1 + RAW_DISCOVERY_MAX_VALUE_BYTES, eq_line_end].min
                q = buf.byteindex(vb.chr, v_start + 1)
                v_cursor = q && q < v_lim ? q : v_lim
                state[:work_budget] -= (v_cursor - v_start + 1)
                raw_v = buf.byteslice(v_start + 1, v_cursor - v_start - 1).force_encoding('UTF-8').scrub
                decoded_v = (query_delim || raw_v.include?('%')) ? decode_component(raw_v) : nil
                remember_raw_secret(decoded_k, raw_v, decoded_v, session_id, state)
                pos = v_cursor if v_cursor > pos
              elsif pos + 1 < end_byte
                vs = pos + 1
                v_lim = [vs + RAW_DISCOVERY_MAX_VALUE_BYTES, end_byte].min
                if vs >= eq_delim
                  vc = vs
                  while vc < v_lim
                    c = buf.getbyte(vc)
                    break if c == 38 || c == 35 || c == 34 || c == 39 || raw_space_byte?(c)
                    break if !is_form && (c == 59 || c == 44 || c == 41 || c == 93 || c == 125)
                    vc += 1
                  end
                  eq_delim = vc
                end
                vc = eq_delim < v_lim ? eq_delim : v_lim
                state[:work_budget] -= (vc - vs + 1)
                raw_v = buf.byteslice(vs, vc - vs).force_encoding('UTF-8').scrub
                decoded_v = (is_form || query_delim || raw_v.include?('%')) ? decode_component(raw_v) : nil
                remember_raw_secret(decoded_k, raw_v, decoded_v, session_id, state)
                pos = vc - 1 if vc > pos + 1
              end
            end
          else
            pos += 1 while pos + 1 < end_byte && buf.getbyte(pos + 1) == 61
          end
          pos += 1
        end
      end
      def observe_credentials(value, key, depth, budget, session_id = nil)
        budget[0] -= 1
        raise Limit if depth > 64 || budget[0] < 0
        klass = Codec.type(value)
        if klass == Hash
          value.each do |name, item|
            next unless Codec.type(name) == String || Codec.type(name) == Symbol
            name = name.name if Codec.type(name) == Symbol
            path = key && !key.empty? ? key + '.' + name : name
            budget[1] -= path.bytesize
            raise Limit if budget[1] < 0
            observe_credentials(item, path, depth + 1, budget, session_id)
          end
        elsif klass == Array
          value.each { |item| observe_credentials(item, key, depth + 1, budget, session_id) }
        elsif klass == String && key && named_credential?(key, value)
          budget[1] -= value.bytesize
          raise Limit if budget[1] < 0
          return if session_id && value == session_id
          Auto.register_secret(value)
          Auto.register_secret(value.sub(/\A\S+\s+/, '')) if leaf(key).end_with?('authorization')
        end
      end
      # `policy` is set only by scrub_provider_response, for the parsed provider
      # response it was given. Nested JSON strings never inherit it.
      # `hinted` says that `hints` already hold the media context of this value's own siblings, read from the attributes as
      # they came (before a hide setting replaced any of them), so the value is not indexed again.
      # `attributes` says that the value is a span's attribute map (or an event's or link's): each of them stands alone.
      # `user` says that the value stands in a mapping beside a member that names a user.
      def scrub(value, secrets = [], key = nil, depth = 0, budget = Budget.new, media = false, audio = false, hints = {}, framed = true, lossy: false, on_media: nil, policy: nil, hinted: false, attributes: false, user: false)
        secrets = normalized_secrets(secrets) if depth.zero?
        budget.spend
        raise Limit if depth > CATALOG['limits']['max_depth']
        path = key || ''
        # A path of more than limits.max_depth components exports the whole value as the placeholder (see the rescue).
        path_budget(path)
        budget.spend(path.bytesize + path_parts(path).length)
        # The session id set through the agent's API (attribute key exactly
        # session.id) is correlation data, not a credential: it is exempt from
        # the name rule only, as in the Node SDK. Registered secrets and
        # credential value shapes inside it are still scrubbed below, and every
        # other session-named key keeps the rule.
        return REDACTED if named_credential?(path, value, user) && !(depth == 1 && path == SESSION_ID)
        klass = Codec.type(value)
        if depth == 1 && klass == String && IDENTIFIERS.include?(path) && (marker = identifier_marker(value))
          budget.spend(value.bytesize)
          return marker
        end
        if klass == Hash
          hints = index_hints(value, path, hints, budget) unless hinted
          user = !attributes && CredentialRule.names_user?(value)
          # A provider-root logprob token skips only the key-name rule. Its
          # value still meets registered secrets and credential shapes, and a
          # masked token also masks its bytes, which spell the same text.
          token = policy&.token_parents&.key?(value) ? value['token'] : nil
          # The token's escaped spelling is read here, where its byte alias is decided: the bytes spell the token, so
          # a token that a registered secret or a URL edit owns through one layer of JSON escapes masks them too.
          clean_token = escaped_token(scrub(token, secrets, nil, depth + 1, budget), secrets, budget) if token
          masked_bytes = token && clean_token != token
          masked_text = policy&.masked_text&.[](value)
          masked_choice = policy&.masked_choices&.key?(value)
          value.each_with_object({}) do |(k, v), out|
            name = Codec.type(k) == Symbol ? k.name : safe_string(k)
            cleaned = clean_string(name, secrets, budget)
            child_path = path.empty? ? name : path + '.' + name
            item =
              if (masked_choice && name == 'logprobs') || masked_text&.key?(name) || (masked_bytes && name == 'bytes')
                REDACTED
              elsif token && Codec.type(k) == String && k == 'token'
                clean_token
              else
                scrub(v, secrets, child_path, depth + 1, budget, media, audio, hints, lossy: lossy, on_media: on_media, policy: policy, user: user)
              end
            # Keys that are one after scrubbing keep one key, in the first one's place, with the placeholder as its value.
            # Past the span's work bound every name is the placeholder: the last value written under it is the one kept.
            out[cleaned] = out.key?(cleaned) && !budget.work_spent? ? REDACTED : item
          end
        elsif klass == Array
          raise Limit if value.length > Budget::MAX_NODES
          payload = media_context(path, media, audio, hints)[2] || (lossy && lossy_media_path?(path))
          numeric = [Integer, Float, TrueClass, FalseClass]
          if payload && !value.empty? && value.all? { |item| numeric.include?(Codec.type(item)) }
            on_media&.call
            return MEDIA['other_replacement']
          end
          value.each_with_index.map { |v, i| scrub(v, secrets, path + '.' + i.to_s, depth + 1, budget, media, audio, hints, lossy: lossy, on_media: on_media, policy: policy, user: user) }
        elsif klass == String
          budget.spend(value.bytesize)
          value = Config.utf8(value) # a stray byte costs that byte, not the span
          replacement = string_media(value, path, media, audio, hints, lossy, framed)
          if replacement
            on_media&.call
            return replacement
          end
          document = omit_document_media(value, path, depth, budget, media, audio, hints, lossy, on_media)
          value = document if document
          cleaned = clean_string(value, secrets, budget, framed, !document.nil?)
          on_media&.call if cleaned != value && cleaned.include?('<omitted:')
          cleaned
        elsif [Integer, Float, TrueClass, FalseClass, NilClass].include?(klass)
          # The span has used all the matching work it may: no leaf of it is read, whatever its type.
          return REDACTED if budget.work_spent?
          if klass != NilClass && (media_context(path, media, audio, hints)[2] || (lossy && lossy_media_path?(path)))
            on_media&.call
            return MEDIA['other_replacement']
          end
          klass == Float && !value.finite? ? (value.nan? ? 'NaN' : (value.positive? ? 'Infinity' : '-Infinity')) : value
        else
          clean_string(Codec.type_name(value), secrets, budget)
        end
      rescue PathBudget
        # A name (a path, a map key, a hint, a pair name in text) of more than limits.max_depth components: the exported
        # value as a whole is the placeholder. In an attribute map each attribute is one exported value.
        raise unless depth.zero?
        attributes && Codec.type(value) == Hash ? scrub_attribute_map(value, secrets, media, audio, hints, framed, lossy, on_media) : REDACTED
      end
      # A session, user or conversation id that holds a key becomes a marker of its own, so that two sessions stay two sessions.
      # nil for any other id.
      def identifier_marker(value)
        text = Config.utf8(value)
        return if CredentialRule.shape_runs(CredentialRule.narrow(text)).empty?
        require 'digest' # only here: such an id is rare, and the application's own version is loaded by then
        "<redacted:#{::Digest::SHA256.hexdigest(text)[0, 12]}>"
      rescue LoadError
        REDACTED
      end
      # The omission of a string that is media as a whole, or nil.
      def string_media(value, path, media, audio, hints, lossy, framed = true)
        replacement = media_replacement(value, path, media, audio, hints, framed)
        return replacement if replacement || !lossy || value == REDACTED || OMISSION.match?(value)
        MEDIA['other_replacement'] if lossy_media_path?(path) || lossy_base64?(value, path, hints)
      end
      # Text that a second member of the same name could hold as media: the parser keeps only the last one.
      MAYBE_MEDIA = %r{data:|base64|mime|media_type|audio|image|video|[A-Za-z0-9+/_-]{64}}i
      # A string that is a JSON object or array, with the media of its members omitted. Without media it is the string itself,
      # with its own spacing, numbers and order. nil when it is no JSON: it is then read as text, whatever it begins with.
      def omit_document_media(value, path, depth, budget, media, audio, hints, lossy, on_media)
        return nil unless value.lstrip.start_with?('{', '[')
        parsed, duplicates = Codec.parse_members(value)
        context = media_context(path, media, audio, hints)
        cleaned = omit_media(parsed, '', depth + 1, budget, context[0], context[1], {}, lossy, on_media)
        cleaned != parsed || (duplicates && MAYBE_MEDIA.match?(value)) ? Codec.generate(cleaned) : value
      rescue Codec::ParserError
        nil
      end
      # The media pass over a parsed document: as scrub decides it, and nothing else. Names and texts are read by
      # CredentialRule, on the document as it is written.
      def omit_media(value, path, depth, budget, media, audio, hints, lossy, on_media)
        budget.spend
        raise Codec::NestingError if depth > CATALOG['limits']['max_depth']
        path_budget(path)
        klass = Codec.type(value)
        if klass == Hash
          hints = index_hints(value, path, hints, budget)
          value.to_h { |name, item| [name, omit_media(item, path.empty? ? name : path + '.' + name, depth + 1, budget, media, audio, hints, lossy, on_media)] }
        elsif klass == Array
          raise Limit if value.length > Budget::MAX_NODES
          if !value.empty? && value.all? { |item| [Integer, Float, TrueClass, FalseClass].include?(Codec.type(item)) } &&
             (media_context(path, media, audio, hints)[2] || (lossy && lossy_media_path?(path)))
            on_media&.call
            return MEDIA['other_replacement']
          end
          value.each_with_index.map { |item, index| omit_media(item, path + '.' + index.to_s, depth + 1, budget, media, audio, hints, lossy, on_media) }
        elsif klass == String
          budget.spend(value.bytesize)
          replacement = string_media(value, path, media, audio, hints, lossy)
          unless replacement
            document = omit_document_media(value, path, depth, budget, media, audio, hints, lossy, on_media)
            return document if document
            edits = text_media_edits(value, budget, true)
            return value if edits.empty?
            # Media inside the value of a credential: the whole value is one placeholder.
            replacement = CredentialRule.apply(value, edits.concat(CredentialRule.edits(value)))
          end
          on_media&.call
          replacement
        elsif klass != NilClass && (media_context(path, media, audio, hints)[2] || (lossy && lossy_media_path?(path)))
          on_media&.call
          MEDIA['other_replacement']
        else
          value
        end
      end
      # An attribute map one of whose attributes holds a name past the depth budget: that attribute's value is the
      # placeholder, and the other attributes are scrubbed together (their sibling hints included) as usual.
      def scrub_attribute_map(value, secrets, media, audio, hints, framed, lossy, on_media)
        deep = value.select do |name, item|
          Codec.type(scrub({name => item}, secrets, nil, 0, Budget.new, media, audio, {}, framed, lossy: lossy)) != Hash
        end
        # A deep name that is a media hint (a MIME or type name) leaves its siblings' context unknown: fail closed.
        deep.each_key do |name|
          folded = leaf(Codec.type(name) == Symbol ? name.name : safe_string(name))
          raise Limit if MIME['names'].include?(folded) || %w[type format].include?(folded)
        end
        out = scrub(value.reject { |name, _| deep.key?(name) }, secrets, nil, 0, Budget.new, media, audio, hints, framed, lossy: lossy, on_media: on_media)
        raise Limit unless Codec.type(out) == Hash
        deep.each_key do |name|
          cleaned = begin
            clean_string(Codec.type(name) == Symbol ? name.name : safe_string(name), secrets.select { |secret| Codec.type(secret) == String && secret.length >= 8 }.uniq.sort_by { |secret| [-secret.length, secret] })
          rescue Limit
            next
          end
          out[cleaned] = REDACTED
        end
        out
      end
      # A logprob token's escaped-spelling edits (export_text), charged to the
      # response's budget. The token is the enclosing value: exhaustion makes it the placeholder, which masks its bytes.
      def escaped_token(text, secrets, budget)
        return text unless Codec.type(text) == String && text.include?('\\')
        export_text(text, secrets, budget)
      rescue EscapedBudget
        REDACTED
      end
      ResponsePolicy = Struct.new(:token_parents, :masked_choices, :masked_text)
      def response_roots(value)
        return [value] unless Codec.type(value) == Array
        raise Limit if value.length > Budget::MAX_NODES
        value
      end
      # The exact objects that hold a catalog logprob token, reached from this
      # root through real arrays. Identity, not equality: an equal object
      # elsewhere (tool output, user content) gets no exemption.
      def response_token_parents(value, rule, budget)
        parents = {}.compare_by_identity
        return parents unless rule
        visit = lambda do |node, path, depth|
          budget.spend
          raise Limit if depth > CATALOG['limits']['max_depth']
          segment = path.first
          rest = path.drop(1)
          if segment == '*'
            next unless Codec.type(node) == Array
            raise Limit if node.length > Budget::MAX_NODES
            node.each { |item| visit.call(item, rest, depth + 1) }
          elsif Codec.type(node) != Hash
            next
          elsif rest.empty?
            parents[node] = true if segment == 'token' && Codec.type(node['token']) == String
          else
            visit.call(node[segment], rest, depth + 1)
          end
        end
        response_roots(value).each { |root| rule['paths'].each { |path| visit.call(root, path, 0) unless path.empty? } }
        parents
      end
      # Privacy catalog version 3 `logprob_tokens`: the explicit entry point for
      # a parsed provider response (or a buffered array of its stream chunks)
      # that a caller received from its own provider parser. Logprob tokens at
      # the catalog's exact paths are checked against registered secrets and
      # credential shapes, not key-name rules. When value masking changes a
      # choice's message or delta text, that choice's whole logprobs block is
      # masked; buffered chunks are joined by choice index first, so a secret
      # split across deltas masks every delta and block of that choice. Other
      # input, unknown formats and nested JSON strings use the strict generic
      # rules. Raises Limit when the shared budget is exhausted.
      def scrub_provider_response(value, secrets = [], format = 'openai.chat')
        rule = LOGPROB_FORMATS[format]
        return scrub(value, secrets) unless rule
        secrets = normalized_secrets(secrets)
        budget = Budget.new
        policy = ResponsePolicy.new(response_token_parents(value, rule, budget), {}.compare_by_identity, {}.compare_by_identity)
        streaming = Codec.type(value) == Array
        changed = lambda do |text|
          text.include?(REDACTED) || text.include?('__REDACTED__') || scrub(text, secrets, nil, 0, budget) != text
        end
        slots = {}
        response_roots(value).each do |root|
          next unless Codec.type(root) == Hash
          choices = root['choices']
          next unless Codec.type(choices) == Array
          raise Limit if choices.length > Budget::MAX_NODES
          choices.each_with_index do |choice, position|
            budget.spend
            next unless Codec.type(choice) == Hash
            index = choice['index']
            # A streamed choice without an index cannot be joined to its other
            # deltas, so its logprobs cannot be proven safe.
            if streaming && !(Codec.type(index) == Integer && index >= 0)
              policy.masked_choices[choice] = true
              next
            end
            slot = (slots[streaming ? index : position] ||= {choices: [], text: {}, masked: false})
            fields = []
            rule['text_paths'].each do |text_path|
              parent = choice
              text_path[0...-1].each { |part| parent = Codec.type(parent) == Hash ? parent[part] : nil }
              next unless Codec.type(parent) == Hash
              name = text_path.last
              field = parent[name]
              next if field.nil?
              fields << [parent, name]
              unless Codec.type(field) == String
                slot[:masked] = true
                next
              end
              slot[:masked] = true if changed.call(field)
              next unless streaming
              joined = (slot[:text][text_path] || '') + field
              raise Limit if joined.length > CATALOG['limits']['max_text_chars']
              slot[:text][text_path] = joined
            end
            slot[:choices] << [choice, fields]
          end
        end
        slots.each_value do |slot|
          # A secret or shape can cross delta boundaries: check the joined text.
          slot[:masked] = true if slot[:text].each_value.any? { |joined| changed.call(joined) }
          next unless slot[:masked]
          slot[:choices].each do |choice, fields|
            policy.masked_choices[choice] = true
            next unless streaming
            fields.each { |parent, name| (policy.masked_text[parent] ||= {})[name] = true }
          end
        end
        scrub(value, secrets, nil, 0, budget, policy: policy)
      end
      # Credentials named in a parsed provider response, for the caller to
      # register. Catalog logprob tokens are model text here, not credentials.
      def discover_provider_response_secrets(value, format = 'openai.chat')
        budget = Budget.new
        parents = response_token_parents(value, LOGPROB_FORMATS[format], budget)
        found = []
        collect = lambda do |node, key, depth|
          budget.spend
          raise Limit if depth > 64
          klass = Codec.type(node)
          if klass == Hash
            node.each do |name, item|
              next unless Codec.type(name) == String || Codec.type(name) == Symbol
              name = name.name if Codec.type(name) == Symbol
              next if name == 'token' && Codec.type(item) == String && parents.key?(node)
              collect.call(item, key ? key + '.' + name : name, depth + 1)
            end
          elsif klass == Array
            node.each { |item| collect.call(item, key, depth + 1) }
          elsif klass == String && key && named_credential?(key, node)
            found << node
            found << node.sub(/\A\S+\s+/, '') if leaf(key).end_with?('authorization')
          end
        end
        collect.call(value, nil, 0)
        found.select { |secret| secret.length >= 8 }.uniq.sort_by { |secret| [-secret.length, secret] }
      end
      # Upstream scrubbing must not lose a wire span on malformed provider data,
      # nor hand unsafe wire content to other processors. Clear the affected
      # value, then let the authoritative snapshot sanitize every export surface.
      def best_effort_scrub(value, secrets = nil)
        scrub(value, secrets || Auto.secret_values)
      rescue StandardError
        klass = Codec.type(value)
        klass == Hash ? {} : (klass == Array ? [] : '')
      end
      # A malformed content value must fail closed without erasing safe outcome,
      # usage, timing or projection-loss metadata. Never infer that arbitrary
      # application attributes are safe; only protected A7 families and an exact,
      # finite fractional sampling double qualify.
      # Its key Budget and value Budget are its own, apart from the snapshot's (see MATCH_SPAN_WORK).
      # `snapshot` is the secrets the caller already read for the span (fallback_secrets; nil when the registry could not
      # be read): it is used as given and the registry is not read again. Without it the registry is read here.
      def safe_metadata(attributes, secrets = nil, lossy: false, snapshot: :read)
        return {} unless Codec.type(attributes) == Hash
        ratio = attributes.fetch(SamplingRatio::ATTRIBUTE, nil)
        safe_ratio = if Codec.type(ratio) == Float && SamplingRatio.fractional?(ratio)
                       {SamplingRatio::ATTRIBUTE => ratio}
                     else
                       {}
                     end
        begin
          if snapshot == :read
            known = Auto.secret_values
            known += secrets if secret_list?(secrets)
            known = normalize_secrets(known).uniq.sort_by { |secret| [-secret.length, secret] }
          else
            known = snapshot
          end
        rescue StandardError
          known = nil
        end
        result = safe_ratio.dup; budget = Budget.new; key_budget = Budget.new
        # Recovery must use the same complete sibling context as the normal walk.
        # If indexing fails, no protected-prefix value is safe to recover.
        hints = index_hints(attributes)
        attributes.each_with_index do |(key, value), index|
          break if index >= Budget::MAX_NODES
          next unless Codec.type(key) == String && (family = AttributeProjection.protected_family(key))
          # A protected prefix does not make an application's suffix safe. If
          # registry access failed, only fixed schema keys can keep numeric data.
          next if !known && family == 4 && !FALLBACK_USAGE_KEYS.include?(key)
          begin
            cleaned_key = known ? clean_string(key, known, key_budget) : key
            if [Integer, Float, TrueClass, FalseClass].include?(Codec.type(value))
              # Numeric values cannot echo string credentials, but their keys can.
              # Keep key/value budgets separate so an oversized identity value
              # cannot erase otherwise safe drop/usage counters.
              cleaned = scrub(value, [], key, 0, Budget.new, false, false, hints, lossy: lossy)
            elsif known
              cleaned = scrub(value, known, key, 0, budget, false, false, hints, lossy: lossy)
            else
              next
            end
            # Keys that are one after scrubbing keep one key, with the placeholder as its value.
            result[cleaned_key] = result.key?(cleaned_key) ? REDACTED : cleaned
          rescue StandardError
            next
          end
        end
        result
      rescue StandardError
        # Unlike content prefixes, the fixed numeric ratio needs no sibling
        # context or secret registry, even if indexing the content itself fails.
        safe_ratio || {}
      end
      def scrub_attributes(attributes)
        scrub(attributes, Auto.secret_values, attributes: true)
      rescue StandardError
        safe_metadata(attributes)
      end
      Admission = Struct.new(:omitted, :lossy, :failed)
      # Remember decisions, never raw payloads, before SDK admission. This shadow
      # belongs only to our export view; the host's values and limits stay native.
      def media_admission(attributes, count_limit: nil, length_limit: nil, previous: nil)
        omitted = previous ? previous.omitted.dup : {}
        lossy = previous&.lossy || false
        return Admission.new(omitted, lossy, previous&.failed) if attributes.nil?
        raise Limit unless Codec.type(attributes) == Hash
        lossy ||= count_limit && attributes.size > count_limit
        budget = Budget.new
        hints = index_hints(attributes, '', {}, budget)
        attributes.each do |key, value|
          raise Limit unless Codec.type(key) == String
          # Empty payloads carry no bytes yet, but their media context must
          # survive admission if the SDK drops the hint before a later setter.
          omitted[key] = true if media_context(key, false, false, hints)[2]
          scrub(value, [], key, 0, budget, false, false, hints, on_media: -> { omitted[key] = true })
          values = Codec.type(value) == Array ? value : [value]
          lossy ||= length_limit && values.any? { |item| Codec.type(item) == String && item.length > length_limit }
        end
        Admission.new(omitted, !!lossy, previous&.failed)
      rescue StandardError
        Admission.new(omitted || {}, true, true)
      end
      def admitted_attributes(attributes, admission)
        return attributes || {} unless admission
        raise Limit unless attributes.nil? || Codec.type(attributes) == Hash
        (attributes || {}).each_with_object({}) do |(key, value), result|
          klass = Codec.type(value)
          empty = klass == NilClass || (klass == Array && value.empty?)
          result[key] = admission.omitted[key] && !empty ? MEDIA['other_replacement'] : value
        end
      end
      def truncated_attributes?(attributes)
        return false unless Codec.type(attributes) == Hash
        raise Limit if attributes.size > Budget::MAX_NODES
        attributes.any? do |_, value|
          values = Codec.type(value) == Array ? value : [value]
          raise Limit if values.size > Budget::MAX_NODES
          values.any? { |item| Codec.type(item) == String && item.end_with?('...') }
        end
      end
      def hide_errors?(config)
        # A recognised hide_error_details value wins, and an unrecognised one hides.
        # When it is not set, any content hide switch also hides error text.
        explicit = config.hide_setting('hide_error_details')
        return explicit unless explicit.nil?
        %w[hide_inputs hide_outputs hide_input_messages hide_output_messages hide_input_text hide_output_text].any? { |k| config.hidden?(k) }
      end
      # The operation name as the attributes carry it (a String), or nil. A String key and a Symbol key that read the same are
      # one attribute name after `hidden_by_name`, where the last one wins; the operation name is the last one too.
      def operation_name(attributes)
        return nil unless Codec.type(attributes) == Hash
        found = nil
        attributes.each do |key, value|
          found = value if Codec.type(value) == String && (Codec.type(key) == Symbol ? key.name : key) == 'gen_ai.operation.name'
        end
        found
      end
      # The attributes with the hide settings applied by their own names, before scrubbing renames anything.
      def hidden_by_name(attributes, config, operation)
        return attributes unless Codec.type(attributes) == Hash
        named = attributes.each_with_object({}) { |(key, value), out| out[Codec.type(key) == Symbol ? key.name : safe_string(key)] = value }
        mask(named, config, operation)
      end
      def mask(attributes, config, operation = nil)
        hide = ->(key) { config.hidden?(key) }
        attributes.each_with_object({}) do |(k, v), out|
          next if (k == 'input.mime_type' && hide.call('hide_inputs')) || (k == 'output.mime_type' && hide.call('hide_outputs'))
          input = k == 'input' || k.start_with?('input.', 'gen_ai.input.')
          output = k == 'output' || k.start_with?('output.', 'gen_ai.output.')
          input_messages = k == 'gen_ai.input.messages' || k.start_with?('gen_ai.input.messages.')
          output_messages = k == 'gen_ai.output.messages' || k.start_with?('gen_ai.output.messages.')
          system = k == 'gen_ai.system_instructions' || k.start_with?('gen_ai.system_instructions.')
          tools = k == 'gen_ai.tool' || k.start_with?('gen_ai.tool.')
          tool_arguments = k == 'gen_ai.tool.call.arguments'
          tool_result = k == 'gen_ai.tool.call.result'
          tools &&= !(tool_arguments || tool_result || TOOL_IDENTITY_KEYS.include?(k))
          raw = k == 'raw.input' || k.start_with?('raw.input.') || k == 'raw.output' || k.start_with?('raw.output.')
          next if raw && RAW_CONTENT_SWITCHES.any? { |flag| hide.call(flag) }
          parameters = !REQUEST_IDENTITY_KEYS.include?(k) && INVOCATION_FAMILIES.any? { |family| k == family || k.start_with?(family + '.') }
          next if (input_messages || system) && (hide.call('hide_inputs') || hide.call('hide_input_messages'))
          next if output_messages && (hide.call('hide_outputs') || hide.call('hide_output_messages'))
          next if parameters && hide.call('hide_llm_invocation_parameters')
          next if hide_errors?(config) && %w[error.message exception.message exception.stacktrace].include?(k)
          next if hide.call('hide_input_images') && !output && (k.match?(/image|file.*uri|file.*url/i) || (input_messages && k == 'gen_ai.input.messages'))
          next if hide.call('hide_embedding_vectors') && k.include?('embedding') && k.end_with?('.vector')
          input_side = input || system || tools || parameters
          output_side = output
          if k == 'gen_ai.audio.transcript' || k.start_with?('gen_ai.audio.transcript.')
            input_side = (operation || attributes['gen_ai.operation.name']) == 'text_to_speech'; output_side = !input_side
          end
          hidden = (input_side && (hide.call('hide_inputs') || hide.call('hide_input_text'))) || (output_side && (hide.call('hide_outputs') || hide.call('hide_output_text')))
          hidden ||= k == 'input.value' && (hide.call('hide_input_messages') || hide.call('hide_input_images') || hide.call('hide_llm_invocation_parameters'))
          hidden ||= k == 'output.value' && hide.call('hide_output_messages')
          hidden ||= tools && %w[hide_inputs hide_outputs hide_input_text hide_output_text].any? { |flag| hide.call(flag) }
          hidden ||= tool_arguments && TOOL_ARGUMENT_SWITCHES.any? { |flag| hide.call(flag) }
          hidden ||= tool_result && TOOL_RESULT_SWITCHES.any? { |flag| hide.call(flag) }
          out[k] = hidden ? '__REDACTED__' : v
        end
      end
      SafeEvent = Struct.new(:name, :attributes, :timestamp)
      SafeLink = Struct.new(:span_context, :attributes)
      SafeContext = Struct.new(:trace_id, :span_id, :tracestate, :trace_flags, :remote)
      def state(value, secrets, budget)
        return scrub(value, secrets, nil, 0, budget) if Codec.type(value) == String
        hash = ivar(value, :@hash)
        return '' unless Codec.type(hash) == Hash
        scrub(hash, secrets, nil, 0, budget).map { |k, v| "#{k}=#{safe_string(v)}" }.join(',')
      end

      # ---- the export's one emit step ----
      # The escaped spellings (PrivacyCatalog.export_text) are read here only, once, on what the export hands on, after every
      # export decision has read the BASE text: the media and credential-name decisions, the hide masks, the SDK's own
      # value-length and count limits on captured text (capture keeps BASE text), the snapshot's fallbacks and the tracestate
      # members' validity. They are the exact registered secrets and the media of URLs, through one layer of JSON string
      # escapes; credentials in escaped text are read by CredentialRule before. `secrets` is the snapshot the export already took
      # for the span (or value) and `budget` the Budget that scrubbed it: the read is charged to that budget, and the registry
      # is never read again here. A string with no backslash is not read. Budget exhaustion (EscapedBudget) makes the enclosing
      # exported value the placeholder: one attribute of an attribute map, or the whole value otherwise (see emit).

      # The parsed object or array when the string is a JSON document (read on the string that is emitted), else nil.
      def parsed_document(text) = parsed_document_members(text)&.first

      # The parsed object or array and whether the text repeats a member name in any object (Codec.parse_members), or nil
      # when the string is no JSON document.
      def parsed_document_members(text)
        return nil unless text.lstrip.start_with?('{', '[')
        parsed, duplicates = Codec.parse_members(text)
        [Hash, Array].include?(Codec.type(parsed)) ? [parsed, duplicates] : nil
      rescue StandardError
        nil
      end

      # A string is a JSON document when it parses as an object or array (read on the string that is emitted).
      def document?(text) = !parsed_document(text).nil?

      # One emitted string. A document has each of its logical strings (leaves and keys) read for escaped spellings before
      # it is serialized again; any other string is read as it is (export_text). Exhaustion is raised to the enclosing value;
      # any other failure gives the placeholder for this string, as before.
      def emit_string(text, document = nil, secrets = [], budget = Budget.new)
        # The escaped spellings read backslashes only: a string without one is its own result.
        return text unless text.include?('\\')
        found = document == false ? nil : parsed_document_members(text)
        return export_text(text, secrets, budget) unless found
        cleaned, changed = document_spelling(*found, text, secrets, budget)
        # Only a document that changed is serialized again: any other keeps its own spelling.
        changed ? Codec.generate(cleaned) : text
      rescue EscapedBudget
        raise
      rescue StandardError
        REDACTED
      end

      # A parsed document's logical strings read by document_strings: the cleaned value, and whether the document is
      # serialized again. It is when anything was rewritten, or when the text repeats a member name and may hold a secret in
      # escapes: the parser kept the last member, so the earlier one (the discarded member) and its whole value cannot be
      # vouched for by the parsed value. The source is never patched; the parsed value is written.
      def document_spelling(parsed, duplicates, text, secrets, budget)
        changed = [false]
        cleaned = document_strings(parsed, secrets, budget, 0, changed)
        [cleaned, changed[0] || (duplicates && escaped_secret?(text, secrets))]
      end
      # Whether a registered secret stands in the text when its JSON escapes are undone, up to four layers.
      ANY_ESCAPE = %r{\\(?:u[0-9A-Fa-f]{4}|["\\/bfnrt])}
      def escaped_secret?(text, secrets)
        plain = normalized_secrets(secrets).plain
        return false if plain.empty?
        4.times do
          text = text.gsub(ANY_ESCAPE) { |escape| Codec.string_escape(escape.b, 0).first || '' }
          return true if plain.any? { |secret| text.include?(secret) }
          break unless text.include?('\\')
        end
        false
      end

      # The leaves and keys of a parsed document, each read on its own for its remaining literal escapes (export_text). A leaf
      # that is itself a JSON document has its own leaves and keys read the same way. Keys are read before the collision check: two keys that become one keep one key, in the first
      # one's place, with the placeholder as its value. changed[0] is set when anything is rewritten. depth is the depth
      # inside one parsed document (Codec.parse already bounds it); a nested document starts its own.
      def document_strings(value, secrets, budget, depth, changed)
        raise Limit if depth > 64
        klass = Codec.type(value)
        if klass == String
          return value unless value.include?('\\')
          found = parsed_document_members(value)
          if found
            cleaned, nested = document_spelling(*found, value, secrets, budget)
            return value unless nested
            changed[0] = true
            return Codec.generate(cleaned)
          end
          cleaned = export_text(value, secrets, budget)
          changed[0] ||= cleaned != value
          cleaned
        elsif klass == Hash
          value.each_with_object({}) do |(k, v), out|
            key = Codec.type(k) == String && k.include?('\\') ? export_text(k, secrets, budget) : k
            changed[0] ||= key != k
            item = document_strings(v, secrets, budget, depth + 1, changed)
            if out.key?(key)
              changed[0] = true
              out[key] = REDACTED
            else
              out[key] = item
            end
          end
        elsif klass == Array
          value.map { |item| document_strings(item, secrets, budget, depth + 1, changed) }
        else
          value
        end
      end

      # The emit step over an exported value: each string through emit_string, each map key at any depth read as a final
      # string that is no document, and a key that is one with an earlier key only after that keeps the earlier key's place
      # with the placeholder as value. `attributes` says the value is an attribute map (a span's, an event's, a link's, a
      # resource's or a scope's): each attribute is then one exported value, and exhaustion makes only that attribute the
      # placeholder (its key too when the key's own read is the one that ran out). Otherwise the whole value is.
      def emit(value, secrets = [], budget = Budget.new, depth = 0, attributes: false)
        klass = Codec.type(value)
        if attributes && klass == Hash
          value.each_with_object({}) do |(k, v), out|
            key = nil; keyed = false
            begin
              key = Codec.type(k) == String ? emit_string(k, false, secrets, budget) : k
              keyed = true
              item = emit(v, secrets, budget, depth + 1)
            rescue EscapedBudget
              key = REDACTED unless keyed
              item = REDACTED
            end
            out[key] = out.key?(key) ? REDACTED : item
          end
        elsif klass == String
          emit_string(value, nil, secrets, budget)
        elsif klass == Hash
          return REDACTED if depth > 64
          value.each_with_object({}) do |(k, v), out|
            key = Codec.type(k) == String ? emit_string(k, false, secrets, budget) : k
            item = emit(v, secrets, budget, depth + 1)
            out[key] = out.key?(key) ? REDACTED : item
          end
        elsif klass == Array
          return REDACTED if depth > 64
          value.map { |item| emit(item, secrets, budget, depth + 1) }
        else
          value
        end
      rescue EscapedBudget
        raise unless depth.zero?
        REDACTED
      end

      # The single-value export entry: the BASE walk, then the emit step, with one snapshot and one Budget for both.
      def export_value(value, secrets = [], key = nil, depth = 0, budget = Budget.new, *arguments, **options)
        secrets = normalized_secrets(secrets)
        emit(scrub(value, secrets, key, depth, budget, *arguments, **options), secrets, budget, attributes: options[:attributes] == true)
      end

      # The W3C trace-context member grammar (the OpenTelemetry Tracestate.from_string checks), anchored to the whole member.
      TRACESTATE_KEY = /\A(?:[a-z][a-z0-9_\-*\/]{0,255}|[a-z0-9][a-z0-9_\-*\/]{0,240}@[a-z][a-z0-9_\-*\/]{0,13})\z/
      TRACESTATE_VALUE = /\A[\x20-\x2b\x2d-\x3c\x3e-\x7e]{0,255}[\x21-\x2b\x2d-\x3c\x3e-\x7e]\z/

      # Apply the SDK's duplicate, member-count and validity decisions to the
      # BASE list first. Removing an invalidated member must not admit a later
      # duplicate or move a 33rd member into a slot that BASE discarded.
      # The tracestate is one exported value: a member whose read runs out of the span's budget drops the whole list.
      def emit_state(text, secrets = [], budget = Budget.new)
        return text unless Codec.type(text) == String && text.include?('\\')
        text = OpenTelemetry::Trace::Tracestate.from_string(text).to_s if defined?(OpenTelemetry::Trace::Tracestate)
        seen = {}
        text.split(',', -1).first(32).filter_map do |member|
          key, separator, value = member.partition('=')
          next if separator.empty? || !TRACESTATE_KEY.match?(key) || !TRACESTATE_VALUE.match?(value) || seen[key]
          seen[key] = true
          key, value = emit_string(key, false, secrets, budget), emit_string(value, false, secrets, budget)
          "#{key}=#{value}" if TRACESTATE_KEY.match?(key) && TRACESTATE_VALUE.match?(value)
        end.join(',')
      rescue StandardError
        ''
      end
      def resource_attributes(record, resource)
        original = field(record, :resource)
        attributes = Codec.type(original) == ExportResource ? field(original, :attributes) : ivar(original, :@attributes)
        supplied = Codec.type(resource) == ExportResource ? field(resource, :attributes) : ivar(resource, :@attributes)
        raise Limit unless (attributes.nil? || Codec.type(attributes) == Hash) && (supplied.nil? || Codec.type(supplied) == Hash)
        utf8_attributes((attributes || {}).merge(supplied || {}))
      end
      # An application's SDK resource holds environment values (service.name,
      # OTEL_RESOURCE_ATTRIBUTES, the command line) as the SDK read them. Under
      # LANG=C those are tagged US-ASCII even when they hold UTF-8, and no
      # sanitizer check can read such a string. Read names and values as UTF-8
      # first, as the agent does for its own configuration.
      def utf8_attributes(attributes)
        raise Limit if attributes.size > Budget::MAX_NODES
        attributes.each_with_object({}) do |(key, value), result|
          result[Config.utf8(key)] = Codec.type(value) == Array ? value.first(Budget::MAX_NODES + 1).map { |item| Config.utf8(item) } : Config.utf8(value)
        end
      end
      # Failed span content must not erase independently safe service/custom
      # resource identity or the span name. Each recovery has its own bounded
      # traversal; an invalid name cannot erase a safe resource (or vice versa).
      # Registry failure still forbids exporting any recovered string.
      # The name and the resource each scrub with a Budget of their own, apart from the snapshot's (see MATCH_SPAN_WORK); the
      # emit step of each is charged to that same Budget and reads the same secrets. `known` is the span's secrets as the
      # fallback holds them (fallback_secrets), never a new registry read; nil (the registry could not be read) recovers
      # nothing.
      def recover_identity(copy, record, resource, config, known)
        return nil unless known
        begin
          name_budget = Budget.new
          copy.name = emit(scrub(safe_string(field(record, :name)), known, nil, 0, name_budget), known, name_budget)
        rescue StandardError
          nil
        end
        begin
          resource_budget = Budget.new
          attributes = scrub(resource_attributes(record, resource), known, nil, 0, resource_budget, attributes: true)
          attributes.reject! do |key, _|
            !AttributeProjection.protected_family(key) && (AttributeProjection.content_group(key, nil) || key == 'gen_ai.tool' || INVOCATION_FAMILIES.include?(key))
          end
          # The emit step after the selection and the masks, which read the BASE keys.
          copy.resource = ExportResource.new(emit(mask(attributes, config, copy.attributes['gen_ai.operation.name']), known, resource_budget, attributes: true))
        rescue StandardError
          nil
        end
        known
      rescue StandardError
        nil
      end
      # The secrets the fallback of a span reads: the registry values `known` (the span's one read) and the caller's own,
      # normalized; nil when the registry could not be read.
      def fallback_secrets(known, secrets)
        return nil if known.nil?
        known = (known + secrets).uniq if secret_list?(secrets)
        normalized_secrets(known)
      rescue StandardError
        nil
      end
      def snapshot(record, resource, config, secrets = nil)
        # Identity and timing are copied separately, so an error anywhere in the
        # sanitizer cannot drop a span/batch or allow unsanitized content through.
        copy = ExportRecord.new
        %i[kind parent_span_id start_timestamp end_timestamp span_id trace_id trace_flags].each { |key| copy[key] = field(record, key) }
        # SDK releases before 1.10 have no parent_span_is_remote member; their spans report a local parent.
        copy.parent_span_is_remote = record_member?(record, :parent_span_is_remote) ? field(record, :parent_span_is_remote) : false
        flags = copy.trace_flags
        flags = ivar(flags, :@flags) unless Codec.type(flags) == Integer
        copy.trace_flags = Codec.type(flags) == Integer ? flags & 255 : 0
        %i[total_recorded_attributes total_recorded_events total_recorded_links].each do |key|
          count = field(record, key)
          copy[key] = Codec.type(count) == Integer && count >= 0 ? count : 0
        end
        copy.name = ''; copy.attributes = {}; copy.events = []; copy.links = []; copy.tracestate = ''
        copy.resource = ExportResource.new({}); copy.instrumentation_scope = ExportScope.new('', '', {})
        copy.status = LocalStatus.new(0, '')
        source = field(record, :attributes) || {}; lossy = false
        # The span's snapshot of secrets and its Budget, kept for the emit step of the fallback below.
        span_secrets = span_budget = nil; registry_read = false
        begin
          budget = span_budget = Budget.new
          admission = ivar(record, :@traceai_media) || {}
          raise Limit unless Codec.type(admission) == Hash
          event_media = admission[:events] || {}; link_media = admission[:links] || {}
          raise Limit unless Codec.type(event_media) == Hash && Codec.type(link_media) == Hash
          evidence = [admission[:attributes], *event_media.values, *link_media.values].compact
          raise Limit if evidence.size > Budget::MAX_NODES || evidence.any? { |item| Codec.type(item) != Admission }
          source = admitted_attributes(source, admission[:attributes])
          lossy = copy.total_recorded_attributes > source.size || evidence.any?(&:lossy) || truncated_attributes?(source)
          original_events = field(record, :events) || []; original_links = field(record, :links) || []
          raise Limit unless Codec.type(original_events) == Array && Codec.type(original_links) == Array
          raise Limit if original_events.size + original_links.size > Budget::MAX_NODES
          lossy ||= original_events.any? { |event| truncated_attributes?(part(event, :attributes)) } ||
                    original_links.any? { |link| truncated_attributes?(part(link, :attributes)) }
          status = field(record, :status)
          code = Codec.type(status) == LocalStatus ? field(status, :code) : ivar(status, :@code)
          description = Codec.type(status) == LocalStatus ? field(status, :description) : ivar(status, :@description)
          code = 0 unless Codec.type(code) == Integer
          code = {0 => 1, 1 => 0, 2 => 2}.fetch(code, 0) unless Codec.type(status) == LocalStatus
          # A safe numeric status survives even when content sanitization fails.
          copy.status = LocalStatus.new([0, 1, 2].include?(code) ? code : 0, '')
          registry_read = true
          known = Auto.secret_values
          secrets = secrets ? (known + secrets).uniq.sort_by { |value| -value.length } : known
          # Read and sorted once for the whole span.
          secrets = span_secrets = normalized_secrets(secrets)
          raise Limit if admission[:failed] || evidence.any?(&:failed)
          # Identity (name, status text, resource, scope) is scrubbed before the attributes, so a span whose attribute
          # values use up the span's matcher work (MATCH_SPAN_WORK) keeps its identity. The hide masks that need the
          # operation name read it from the attributes as they came (see below), so they do not wait for the scrub.
          name = scrub(safe_string(field(record, :name)), secrets, nil, 0, budget)
          status_text = hide_errors?(config) ? '__REDACTED__' : scrub(safe_string(description || ''), secrets, nil, 0, budget)
          resource_scrubbed = scrub(hidden_by_name(resource_attributes(record, resource) || {}, config, operation_name(source)), secrets, nil, 0, budget, attributes: true)
          scope = field(record, :instrumentation_scope)
          structured = Object.instance_method(:is_a?).bind_call(scope, Struct)
          scope_name = structured ? field(scope, :name) : ivar(scope, :@name)
          scope_version = structured ? field(scope, :version) : ivar(scope, :@version)
          scope_attrs = Codec.type(scope) == ExportScope ? field(scope, :attributes) : ivar(scope, :@attributes)
          scope_name_scrubbed = scrub(safe_string(scope_name || ''), secrets, nil, 0, budget)
          scope_version_scrubbed = scrub(safe_string(scope_version || ''), secrets, nil, 0, budget)
          scope_attrs_scrubbed = scrub(hidden_by_name(scope_attrs || {}, config, operation_name(source)), secrets, nil, 0, budget, attributes: true)
          # The operation name is an identity field: it is read from the attributes as they came, so a span that passes its
          # work bound before the name still tells a spoken input from a spoken output.
          operation = operation_name(source)
          # The hide settings decide by the attribute's own name, so they apply to the attributes as they came, before any
          # name is replaced by the placeholder; the same masks run again on the scrubbed names below.
          # The media context (a mime type beside a payload) is read from the same original attributes: a hide setting that
          # replaces a mime type must not take the context from the payload that sits beside it.
          hints = index_hints(source, '', {}, budget)
          attributes = scrub(hidden_by_name(source, config, operation), secrets, nil, 0, budget, false, false, hints, lossy: lossy, hinted: true, attributes: true)
          apply_media = lambda do |attrs, decision|
            admitted = admitted_attributes(attrs, decision)
            original_hints = Codec.type(admitted) == Hash ? index_hints(admitted, '', {}, budget) : {}
            mask(scrub(hidden_by_name(admitted, config, operation), secrets, nil, 0, budget, false, false, original_hints, lossy: lossy, hinted: true, attributes: true), config, operation)
          end
          # Every BASE value of the span (events, links and both tracestates included) is scrubbed before any emit step
          # runs: the emit step is charged to the same Budget, and its exhaustion must cost only the value it was reading,
          # never a later BASE scrub (and with it the whole span).
          base_events = original_events.map do |event|
            budget.spend
            [scrub(safe_string(part(event, :name)), secrets, nil, 0, budget), apply_media.call(part(event, :attributes), event_media[event.object_id]), part(event, :timestamp)]
          end
          base_links = original_links.map do |link|
            budget.spend
            ctx = part(link, :span_context)
            link_flags = ivar(ctx, :@trace_flags)
            link_flags = ivar(link_flags, :@flags) unless Codec.type(link_flags) == Integer
            link_flags = Codec.type(link_flags) == Integer ? link_flags & 255 : 0
            [ctx, state(ivar(ctx, :@tracestate), secrets, budget), link_flags, apply_media.call(part(link, :attributes), link_media[link.object_id])]
          end
          base_state = state(field(record, :tracestate), secrets, budget)
          # every surface below goes through the emit step (emit, emit_state) as it is handed on, after the masks,
          # the media decisions and the tracestate's BASE text: no decision reads emitted text. The emit step reads the
          # span's snapshot of secrets (`secrets`, read once above) and is charged to the span's Budget; identity first.
          safe_name = emit(name, secrets, budget)
          safe_status = LocalStatus.new(copy.status.code, emit(status_text, secrets, budget))
          safe_resource = ExportResource.new(emit(mask(resource_scrubbed, config, operation), secrets, budget, attributes: true))
          safe_scope = ExportScope.new(emit(scope_name_scrubbed, secrets, budget), emit(scope_version_scrubbed, secrets, budget),
                                       emit(mask(scope_attrs_scrubbed, config, operation), secrets, budget, attributes: true))
          safe_attributes = emit(mask(attributes, config, operation), secrets, budget, attributes: true)
          events = base_events.map do |event_name, event_attributes, timestamp|
            SafeEvent.new(emit(event_name, secrets, budget), emit(event_attributes, secrets, budget, attributes: true), timestamp)
          end
          links = base_links.map do |ctx, link_state, link_flags, link_attributes|
            SafeLink.new(SafeContext.new(ivar(ctx, :@trace_id), ivar(ctx, :@span_id), emit_state(link_state, secrets, budget), link_flags, ivar(ctx, :@remote) == true),
                         emit(link_attributes, secrets, budget, attributes: true))
          end
          tracestate = emit_state(base_state, secrets, budget)
          # Commit only after every field succeeds: fail closed on limits/errors.
          copy.name = safe_name; copy.attributes = safe_attributes; copy.status = safe_status
          copy.resource = safe_resource; copy.instrumentation_scope = safe_scope
          copy.events = events; copy.links = links; copy.tracestate = tracestate
        rescue StandardError => e
          # By the names the attributes came with, as the main path does: a registered secret inside a name changes the name
          # the scrub gives it, and the hide settings still decide by the original.
          named = begin
            hidden_by_name(source, config, operation_name(source))
          rescue StandardError
            source
          end
          # One registry read per span: the fallback reads the span's snapshot when it was taken. It reads the registry
          # itself, once, only when the main path failed before its own read; a read that failed is not repeated.
          unless registry_read
            known = begin
              Auto.secret_values
            rescue StandardError
              nil
            end
          end
          fallback = span_secrets || fallback_secrets(known, secrets)
          # recover_identity reads the operation name from the BASE attributes; the emit step runs after it.
          recovered = mask(safe_metadata(named, lossy: lossy, snapshot: fallback), config)
          copy.attributes = recovered
          recover_identity(copy, record, resource, config, fallback)
          # The emit step reads the same secrets and is charged to the span's Budget.
          copy.attributes = emit(recovered, fallback || [], span_budget || Budget.new, attributes: true)
          Auto.debug(e)
        end
        copy
      end
    end
  end
end
