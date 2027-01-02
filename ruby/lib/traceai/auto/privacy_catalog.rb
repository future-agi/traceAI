# frozen_string_literal: true
require_relative 'codec'
module TraceAI
  module Auto
    module Privacy
      # Shipping bytes are checked against spec/auto-instrumentation by sync.py.
      # Use our private codec: loading privacy must never activate application gems.
      def self.freeze_catalog(value)
        value.each { |key, item| freeze_catalog(key); freeze_catalog(item) } if value.instance_of?(Hash)
        value.each { |item| freeze_catalog(item) } if value.instance_of?(Array)
        value.freeze
      end
      CATALOG = freeze_catalog(Codec.parse(File.binread(File.join(__dir__, 'privacy.json'))))
      REDACTED = CATALOG.fetch('credentials').fetch('replacement')
      # A list of secrets already read and sorted (see Privacy.normalized_secrets); `plain` is the part of it that holds no placeholder.
      class NormalizedSecrets < Array
        attr_reader :plain
        def initialize(list)
          super(list)
          @plain = list.select { |secret| secret != REDACTED && !secret.include?(REDACTED) }.freeze
        end
      end
      PATTERNS = CATALOG['credentials']['patterns'].map { |item| item['contains'] }.freeze
      EXCLUSIONS = CATALOG['credentials']['exclusions'].map do |item|
        guards = item.fetch('unless_contains_patterns', []).map do |id|
          CATALOG['credentials']['patterns'].find { |pattern| pattern['id'] == id }.fetch('contains')
        end
        # Java's Pattern semantics, as the shared reference reads the exclusions: '.' matches no line terminator.
        source = item['regex'].delete_prefix('^').delete_suffix('$').gsub('.', '[^\\n\\r\\u0085\\u2028\\u2029]')
        [Regexp.new('\\A(?:' + source + ')\\z'), guards.freeze].freeze
      end.freeze
      CONTEXT_EXCLUSIONS = CATALOG['credentials']['contextual_exclusions'].map do |item|
        Regexp.new('\\A(?:' + item['path_regex'].delete_prefix('^').delete_suffix('$') + ')\\z')
      end.freeze
      # Version 3: the closed list of provider-response logprob token paths.
      # Only an explicit, parsed provider response root may use them.
      LOGPROB_FORMATS = CATALOG.fetch('logprob_tokens', {}).fetch('formats', []).to_h { |rule| [rule['format'], rule] }.freeze
      MEDIA = CATALOG.fetch('media')
      MIME = MEDIA.fetch('mime_siblings')
      AUDIO = MEDIA.fetch('audio')
      MAGIC = MEDIA['magic'].map do |rule|
        rule['tests'].map do |test|
          bytes = [test['hex']].pack('H*').bytes.freeze
          [test['offset'], bytes, [test.fetch('mask', 'ff' * bytes.length)].pack('H*').bytes.freeze].freeze
        end.freeze
      end.freeze
      # Per signature, how many characters of the original value (CR/LF included) it needs.
      MAGIC_MIN_CHARS = MEDIA['magic'].map { |rule| rule.fetch('min_chars', 0) }.freeze
      BASE64 = Regexp.new('\\A[' + Regexp.escape(MEDIA['base64_alphabet']) + ']+\\z')
      NOT_BASE64 = ('^' + MEDIA['base64_alphabet'].each_char.map { |char| '\\' + char }.join).freeze # for String#count
      OMISSION = /\A<omitted: (?:[0-9]+ base64 chars|media|data URI)>\z/
      # The whitespace of the spec's patterns (Python's str.isspace, which `\s` reads there): U+0009-U+000D, U+001C-U+0020,
      # U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F and U+3000.
      SPACE_CLASS = '\\t\\n\\v\\f\\r\\x1c-\\x20\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000'
      DATA = Regexp.new('(?<![A-Za-z0-9+.\\-_:])data:[^' + SPACE_CLASS + '"\'<>\\\\]*(?:[\\r\\n]+[A-Za-z0-9+/_=\\-]+)*', Regexp::IGNORECASE)
      URL_SOURCE = '(?:https?://|(?<![^' + SPACE_CLASS + '])[/?])(?:<redacted>|<omitted: (?:[0-9]+ base64 chars|media|data URI)>|[^' +
                   SPACE_CLASS + '"<>\\\\])+'
      URL_VALUE = Regexp.new('\\A(?:' + URL_SOURCE + ')\\z', Regexp::IGNORECASE)
      TEXT = Regexp.new('(?<url>' + URL_SOURCE + ')|(?<data>' + DATA.source + ')', Regexp::IGNORECASE)
      class Limit < StandardError; end
      class PathBudget < Limit; end
      module_function
      def normalize(name) = name.tr('A-Z', 'a-z').delete(CATALOG['normalization']['remove'].join)
      def path_parts(path)
        parts = path.split(/[.\[\]]+/, CATALOG['limits']['max_nodes'] + 2).reject(&:empty?)
        raise Limit if parts.length > CATALOG['limits']['max_nodes']
        parts
      end
      # A decimal component (Python's str.isdecimal, as the shared reference reads it) is an index, not a name.
      def numeric_part?(part) = part.match?(/\A\p{Nd}+\z/)
      def leaf(path) = normalize(path_parts(path).reject { |part| numeric_part?(part) }.last || '')
      def excluded?(name)
        folded = normalize(name)
        EXCLUSIONS.any? { |regex, guards| regex.match?(folded) && guards.none? { |marker| folded.include?(marker) } }
      end
      MAX_DEPTH = CATALOG['limits']['max_depth']
      VOCABULARY = CATALOG['credentials']['vocabulary']['words'].to_h { |word| [word, true] }.freeze
      LETTER_OR_DIGIT = /\A[\p{L}\p{Nd}]\z/
      UPPER = /\A\p{Uppercase}\z/
      LOWER = /\A\p{Lowercase}\z/
      # Version 4 vocabulary: a credential word that is the whole name or one of its segments. A segment is a run of UTF-16
      # units that are letters or decimal digits (a surrogate half delimits), also split where a lowercase letter is followed
      # by an uppercase one; words compare in lowercase.
      def vocabulary?(name)
        lowered = name.gsub("\u0130", 'i').downcase
        return false unless VOCABULARY.each_key.any? { |word| lowered.include?(word) }
        word = +''
        previous = nil
        (name.encode('UTF-16LE').unpack('v*') << 45).each do |unit|
          surrogate = unit.between?(0xD800, 0xDFFF)
          char = surrogate ? nil : unit.chr(Encoding::UTF_8)
          letter = !surrogate && LETTER_OR_DIGIT.match?(char)
          boundary = !letter || (previous && UPPER.match?(char) && LOWER.match?(previous))
          if boundary && !word.empty?
            return true if VOCABULARY[word]
            word = +''
          end
          if letter
            lower = char.downcase
            word << (lower.length == 1 ? lower : (char == "\u0130" ? 'i' : char))
          end
          previous = char
        end
        false
      rescue EncodingError
        true
      end
      # A name of more than limits.max_depth components (each non-empty run between '.', '[' and ']', indices included) is
      # not read: the whole exported value becomes the placeholder (Privacy.scrub catches PathBudget).
      def path_budget(name)
        return unless name.count('.[]') >= MAX_DEPTH
        raise PathBudget if name.split(/[.\[\]]+/).count { |part| !part.empty? } > MAX_DEPTH
      end
      # Whether a name can be a credential name at all, whatever its value: it holds a catalog pattern or a vocabulary word,
      # ancestry and catalog-pinned metric exclusions included. What an export hides is decided by named_credential?, which
      # also reads the value under a vocabulary word (pass, pin, pwd, ...). Contextual exclusions apply only if the catalog lists
      # any; the catalog lists none, and logprob tokens get their exemption only
      # through Privacy.scrub_provider_response. Exemptions never hide an
      # independent marker. The patterns and the vocabulary words are tested per
      # component (an excluded component is not tested), then on the whole name.
      def credential?(name)
        name ||= ''
        # Every component's folded text is a substring of the whole name's, so a name that holds no pattern and no word
        # anywhere is no credential name (exclusions only ever say no). Long names keep the component count check.
        if name.length <= CATALOG['limits']['max_nodes']
          folded = normalize(name)
          lowered = name.gsub("\u0130", 'i').downcase
          return false if PATTERNS.none? { |pattern| folded.include?(pattern) } && VOCABULARY.each_key.none? { |word| lowered.include?(word) }
        end
        raw = path_parts(name).reject { |part| numeric_part?(part) }
        parts = raw.map { |part| normalize(part) }
        excluded = false
        parts.each_with_index do |part, index|
          if excluded?(part)
            excluded = true
          elsif PATTERNS.any? { |pattern| part.include?(pattern) } || vocabulary?(raw[index])
            # Context exclusions only matter to a matching marker. Avoid building
            # every growing prefix for long flattened paths with ordinary names.
            context = parts.first(index + 1).join('.')
            if CONTEXT_EXCLUSIONS.any? { |regex| regex.match?(context) }
              excluded = true
            else
              return true
            end
          end
        end
        !excluded && !excluded?(name) && (PATTERNS.any? { |pattern| normalize(name).include?(pattern) } || vocabulary?(name))
      end
      # Whether a name holds a catalog pattern: its value is hidden whatever it is.
      def pattern_name?(name) = CredentialRule.published?(CredentialRule.narrow(Config.utf8(name)))
      # Whether the value under a name in structured data is a credential. user: a member beside it names a user.
      def named_credential?(name, value, user = false) = pattern_name?(name) || CredentialRule.hides?(name, value, user)
      SIGNED = CATALOG['signed_url']['parameters'].map { |name| normalize(name) }.freeze
      def query_credential?(name)
        SIGNED.include?(normalize(name)) || (CATALOG['signed_url']['also_match_credential_patterns'] && credential?(name))
      end
      def decode_percent(value)
        value.b.gsub(/%[0-9a-f]{2}/i) { |hex| hex[1..].to_i(16).chr }.force_encoding('UTF-8').scrub
      end
      def decode_component(value) = decode_percent(value.tr('+', ' '))
      def omitted(value) = MEDIA['replacement'].sub('{length}', value.length.to_s)
      def data_uri(value)
        return unless value[0, 5].casecmp?('data:')
        metadata, comma, payload = value[5..].partition(',')
        return if comma.empty?
        payload = decode_percent(payload)
        return omitted(payload) if metadata.downcase.end_with?(';base64') && (payload.empty? || BASE64.match?(payload))
        MEDIA['data_uri']['other_replacement']
      end
      # Whether a string holds nothing but characters of base64, line breaks included.
      def base64?(value) = !value.empty? && value.ascii_only? && value.count(NOT_BASE64).zero?
      def magic?(value)
        return false unless base64?(value)
        count = MEDIA['base64_prefix_decoded_bytes']
        # Only the prefix is decoded. No media-sized decoded allocation and no
        # require of the application's possibly pinned base64/default gems.
        prefix = +''
        value.each_char do |char|
          next if char == "\r" || char == "\n"
          prefix << char
          break if prefix.length >= (count * 8 + 5) / 6
        end
        prefix = prefix.tr('-_', '+/')
        # As Python's b64decode(validate=True) reads it: the alphabet was checked above, a prefix of 4k+1 characters is
        # no base64, and the unused low bits of the last character are not checked.
        return false if prefix.length % 4 == 1
        decoded = (prefix + '=' * ((-prefix.length) % 4)).unpack1('m').bytes.first(count)
        MAGIC.each_with_index.any? do |tests, rule|
          value.length >= MAGIC_MIN_CHARS[rule] && tests.all? do |offset, expected, masks|
            expected.each_with_index.all? do |byte, index|
              actual = decoded[offset + index]
              actual && (actual & masks[index]) == (byte & masks[index])
            end
          end
        end
      rescue ArgumentError
        false
      end
      def hint(name, value)
        folded = leaf(name)
        return [false, false] unless MIME['names'].include?(folded) || folded == 'type'
        if Codec.type(value) == Array
          raise Limit if value.length > CATALOG['limits']['max_nodes']
          media = audio = false
          value.each do |item|
            next unless Codec.type(item) == String
            local = hint(name, item)
            media ||= local[0]; audio ||= local[1]
          end
          return [media, audio]
        end
        return [false, false] unless Codec.type(value) == String
        mime = value.split(';', 2).first.to_s.strip.downcase
        if MIME['names'].include?(folded)
          [MIME['prefixes'].any? { |prefix| mime.start_with?(prefix) } || MIME['exact'].include?(mime), mime.start_with?('audio/')]
        else
          [false, folded == 'type' && AUDIO['type_names'].include?(normalize(value))]
        end
      end
      # Only an intact, syntactically complete non-media MIME can establish a
      # text boundary after SDK loss. Ruby's truncation suffix is never safe.
      def safe_mime?(name, value)
        return false unless MIME['names'].include?(leaf(name))
        values = Codec.type(value) == Array ? value : [value]
        raise Limit if values.length > CATALOG['limits']['max_nodes']
        !values.empty? && values.all? do |item|
          Codec.type(item) == String && !item.include?('...') &&
            item.split(';', 2).first.to_s.strip.match?(%r{\A[a-zA-Z0-9!\#$&^_.+\-]+/[a-zA-Z0-9!\#$&^_.+\-]+\z}) && !hint(name, item).any?
        end
      end
      # With lost context, catalog payload paths cannot rely on metadata
      # boundaries or even an intact non-media MIME: a nested media hint may
      # have been evicted. Keep payload ancestry through every descendant.
      def lossy_media_path?(path)
        path_parts(path).any? do |part|
          name = normalize(part)
          !numeric_part?(part) && (MEDIA['unrecognized_base64_fields'].include?(name) || AUDIO['fields'].include?(name) ||
            MIME['payload_fields'].include?(name) || AUDIO['payload_fields'].include?(name))
        end
      end
      def lossy_base64?(value, path, hints)
        prefix = value.delete_suffix('...')
        return false unless prefix.length >= 4 && BASE64.match?(prefix)
        return true if value.end_with?('...')
        node = hints; context = safe = false
        path_parts(path).each do |part|
          local = node && node[nil]
          # Only this value's own sibling can establish a non-media boundary;
          # an ancestor's MIME cannot rule out a missing nested media hint.
          safe = local && local[2] && !local[0] && !local[1] && !local[4]
          context ||= local && local[3]
          node = node && node[part]
        end
        return false if safe
        # A missing hint cannot prove an otherwise untyped base64 value safe.
        # Fixed non-payload schema/metadata fields still retain A7 identity,
        # including error.type (whose name is also an unrecognized type hint).
        # Arbitrary usage suffixes and descendants are not such an exemption.
        schema_path = path_parts(path).reject { |part| numeric_part?(part) }.join('.')
        family = AttributeProjection.protected_family(schema_path)
        return false if family && (family != 4 || FALLBACK_USAGE_KEYS.include?(schema_path))
        return true if context
        !AUDIO['metadata_fields'].include?(leaf(path))
      end
      def index_hints(items, path = '', hints = {}, budget = Budget.new)
        indexed = hints.dup
        items.each do |name, item|
          budget.spend
          next unless Codec.type(name) == String || Codec.type(name) == Symbol
          name = name.name if Codec.type(name) == Symbol
          full_name = path.empty? ? name : path + '.' + name
          # A hint's name has the depth budget of every exported name.
          path_budget(full_name) if Codec.type(item) == String || (Codec.type(item) == Array && item.any? { |value| Codec.type(value) == String })
          parts = path_parts(full_name)
          budget.spend(parts.length)
          media, audio = hint(name, item)
          safe = safe_mime?(name, item)
          mime_name = MIME['names'].include?(leaf(name))
          context = mime_name || %w[type format].include?(leaf(name))
          unsafe = mime_name && !safe
          next unless media || audio || safe || context
          parts.pop while parts.last && numeric_part?(parts.last)
          parts.pop
          # Copy only the modified trie branches: nested-object hints cannot
          # mutate sibling context, and lookups never hash growing path strings.
          node = indexed
          parts.each do |part|
            # A fresh index (in particular a URL query) owns the whole trie. Do
            # not copy a growing branch once per sibling in that same query.
            node = hints.empty? ? (node[part] ||= {}) : (node[part] = (node[part] || {}).dup)
          end
          previous = node[nil] || [false, false]
          node[nil] = [previous[0] || media, previous[1] || audio, previous[2] || safe, previous[3] || context, previous[4] || unsafe]
        end
        indexed
      end
      def media_context(path, media = false, audio = false, hints = {})
        initial = hints[nil] || [false, false]
        media ||= initial[0]; audio ||= initial[1]
        payload = direct_audio = false
        node = hints
        path_parts(path).each do |part|
          node = node && node[part]
          name = normalize(part)
          unless numeric_part?(part)
            media = audio = payload = false if AUDIO['metadata_fields'].include?(name)
            direct_audio = AUDIO['fields'].include?(name)
            audio ||= direct_audio
            payload = true if (media && MIME['payload_fields'].include?(name)) || (audio && AUDIO['payload_fields'].include?(name))
          end
          local = (node && node[nil]) || [false, false]
          media ||= local[0]; audio ||= local[1]
        end
        [media, audio, payload || direct_audio]
      end
      # The sole media predicate. Used for all strings (any key), body/JSON and
      # query values; media_context also handles numeric/bool audio samples.
      def media_replacement(value, path = '', media = false, audio = false, hints = {}, framed = true)
        return if value == REDACTED || OMISSION.match?(value)
        if framed
          replacement = data_uri(value)
          return replacement if replacement
        end
        encoded = base64?(value)
        if magic?(value) || media_context(path, media, audio, hints)[2]
          return encoded ? omitted(value) : MEDIA['other_replacement']
        end
        if encoded && MEDIA['unrecognized_base64_fields'].include?(leaf(path)) && value.length > MEDIA['unrecognized_base64_min_chars_exclusive']
          omitted(value)
        end
      end
      def query_parts(url)
        target, hashmark, fragment = url.partition('#')
        base, question, query = target.partition('?')
        [base, question, query.split('&', -1).map do |pair|
          name, equals, value = pair.partition('=')
          [name, equals, value, decode_component(name), decode_component(value)]
        end, hashmark, fragment]
      end
      # ---- Data URIs in a text ----
      # Positions are character indices. The text is read as an array of characters, so every index is O(1) whatever it holds;
      # regular expressions run on the string at byte offsets (String#byteindex).
      def self.chars_of(source) = source.unpack('U*').map { |code| [code].pack('U') }.freeze
      def self.set_of(source) = chars_of(source).to_h { |char| [char, true] }.freeze
      def self.code_set(codes) = codes.to_h { |code| [[code].pack('U'), true] }.freeze
      # Python's str.isspace.
      ISSPACE = code_set([*9..13, *28..32, 0x85, 0xA0, 0x1680, *0x2000..0x200A, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000])
      ENCODED_SPACES = %w[20 09 0A 0B 0C 0D].to_h { |hex| [hex, true] }.freeze
      ENCODED_NBSP = '%C2%A0'
      JSON_SPACE_ESCAPES = set_of('tnrfb')
      HEX_DIGITS = set_of('0123456789abcdefABCDEF')
      LINE_BREAKS = set_of("\n\r\u0085\u2028\u2029\f\v")
      BASE64_LINE = set_of('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_=-')
      BASE64_ALPHABET = set_of('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_-')
      BASE64_INDEX = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'.each_char.with_index.to_h.merge('-' => 62, '_' => 63).freeze

      # Python slicing over a character array.
      def sub(t, from, to)
        to = t.length if to > t.length
        from < to ? t[from...to].join : ''
      end
      def encoded_equals?(t, at) = t[at] == '%' && t[at + 1] == '3' && (t[at + 2] == 'D' || t[at + 2] == 'd')
      def dashes_space?(char) = ISSPACE.key?(char) && !LINE_BREAKS.key?(char)
      def code_space?(hex) = ISSPACE.key?([hex.to_i(16)].pack('U'))
      def hex4?(text) = text.length == 4 && text.each_char.all? { |char| HEX_DIGITS.key?(char) }

      # The width of the encoded whitespace that starts at start, or 0.
      def encoded_space_ahead(t, start)
        if t[start] == '%'
          return 3 if t[start + 1] && t[start + 2] && ENCODED_SPACES.key?((t[start + 1] + t[start + 2]).upcase)
          return t[start + 1] == 'C' || t[start + 1] == 'c' ? (sub(t, start, start + 6).upcase == ENCODED_NBSP ? 6 : 0) : 0
        end
        if t[start] == '\\'
          return 2 if JSON_SPACE_ESCAPES.key?(t[start + 1])
          if t[start + 1] == 'u'
            digits = sub(t, start + 2, start + 6)
            return 6 if hex4?(digits) && code_space?(digits)
          end
        end
        0
      end

      # Whether pad '=' after body are trailing base64 padding of a ;base64 data URI line.
      def padding?(body, pad, base64, padded, count)
        return false if !base64 || padded || pad > 2 || body.empty? || body.start_with?('-') || ((count + body.length + pad) % 4).nonzero?
        (BASE64_INDEX[body[-1]] % (pad == 1 ? 4 : 16)).zero?
      end

      # The end of the data URI that DATA matched at t[start...stop]: a continuation line belongs to it only while its '='
      # characters are trailing base64 padding, and never when a separator follows it.
      def data_uri_end(t, start, stop)
        head = start + 5
        head += 1 while head < stop && t[head] != "\r" && t[head] != "\n"
        metadata, comma, payload = sub(t, start + 5, head).partition(',')
        base64 = !comma.empty? && metadata.downcase.end_with?(';base64')
        decoded = decode_percent(payload)
        count = decoded.each_char.count { |char| BASE64_ALPHABET.key?(char) }
        padded = decoded.include?('=')
        position = head
        while position < stop
          line = position
          line += 1 while line < stop && (t[line] == "\r" || t[line] == "\n")
          break if line == position
          after = line
          after += 1 while after < stop && BASE64_LINE.key?(t[after])
          break if after == line
          gap = after
          while gap < t.length && (dashes_space?(t[gap]) || encoded_space_ahead(t, gap).positive?)
            width = encoded_space_ahead(t, gap)
            gap += width.positive? ? width : 1
          end
          break if gap < t.length && (t[gap] == '=' || t[gap] == ':' || encoded_equals?(t, gap))
          group = sub(t, line, after)
          body = group.sub(/=+\z/, '')
          pad = group.length - body.length
          break if body.start_with?('--') || body.include?('=') || (pad.positive? && !padding?(body, pad, base64, padded, count))
          count += body.length
          padded ||= pad.positive?
          position = after
        end
        position
      end

      # Character index <-> byte offset maps, for regular expressions over text that is not ASCII only.
      def offset_maps(text)
        chars = [0]
        bytes = Array.new(text.bytesize + 1)
        bytes[0] = 0
        offset = 0
        text.each_char.with_index do |char, index|
          offset += char.bytesize
          chars << offset
          bytes[offset] = index + 1
        end
        [chars, bytes]
      end

      # The matches of DATA (data only) or TEXT, left to right and not overlapping, each data URI cut by data_uri_end:
      # [start, stop, kind, byte start, byte stop].
      def scan_text(pattern, text, data_only)
        ascii = text.ascii_only?
        to_byte, to_char = ascii ? [nil, nil] : offset_maps(text)
        t = nil
        found = []
        position = 0
        length = text.length
        while position <= length
          break unless text.byteindex(pattern, ascii ? position : to_byte[position])
          match = $~
          byte_start, byte_stop = match.byteoffset(0)
          start = ascii ? byte_start : to_char[byte_start]
          stop = ascii ? byte_stop : to_char[byte_stop]
          kind = data_only || match[:url].nil? ? :data : :url
          if kind == :data
            t ||= text.unpack('U*').map { |code| [code].pack('U') }
            stop = data_uri_end(t, start, stop)
            byte_stop = ascii ? stop : to_byte[stop]
          end
          found << [start, stop, kind, byte_start, byte_stop]
          position = stop > start ? stop : start + 1
        end
        found
      end

      # ---- Media in a text, as edits [start, stop, omission] on it ----
      MAYBE_DATA = /data:/i
      def data_edits(text, offset = 0)
        return [] unless MAYBE_DATA.match?(text)
        scan_text(DATA, text, true).filter_map do |start, stop|
          replacement = data_uri(text[start...stop])
          [offset + start, offset + stop, replacement] if replacement
        end
      end
      # Queries are flat objects: index hints before scrubbing any value, keeping duplicates.
      def query_hints(parsed, budget)
        index_hints(parsed.filter_map { |_, equals, _, name, decoded| [name, decoded] unless equals.empty? }, '', {}, budget)
      end
      # A query value decoded, with the place in it that every character came from: [text, starts, stops].
      def decoded_places(raw)
        out = +''
        starts = []
        stops = []
        at = 0
        raw.scan(/(?:%[0-9A-Fa-f]{2}|\+)+|[^%+]+|%/) do |piece|
          unless piece.start_with?('+') || piece.length > 1 && piece.start_with?('%')
            piece.each_char { |char| out << char; starts << at; stops << (at += 1) }
            next
          end
          places = piece.scan(/%..|\+/).map { |escape| [at, at += escape.length] }
          bytes = piece.scan(/%..|\+/).map { |escape| escape == '+' ? 32 : escape[1, 2].to_i(16) }
          index = 0
          bytes.pack('C*').force_encoding(Encoding::UTF_8).each_char do |char|
            out << (char.valid_encoding? ? char : "\uFFFD")
            starts << places[index][0]
            stops << places[index += char.bytesize - 1][1]
            index += 1
          end
        end
        [out, starts, stops]
      end
      # The media of one URL: data URIs in its path and fragment, and each query value that is media or holds a data URI.
      def url_media_edits(url, budget)
        base, question, parsed, hashmark, fragment = query_parts(url)
        edits = data_edits(base)
        unless question.empty?
          hints = query_hints(parsed, budget)
          offset = base.length + 1
          parsed.each do |raw_name, equals, raw_value, name, decoded|
            first = offset + raw_name.length + equals.length
            last = first + raw_value.length
            offset = last + 1
            next if equals.empty?
            if (replacement = media_replacement(decoded, name, false, false, hints))
              edits << [first, last, replacement]
            elsif MAYBE_DATA.match?(decoded)
              text, starts, stops = decoded_places(raw_value)
              data_edits(text).each { |start, stop, piece| edits << [first + starts[start], first + stops[stop - 1], piece] }
            end
          end
        end
        edits.concat(data_edits(fragment, url.length - fragment.length)) unless hashmark.empty?
        edits
      end
      # Base64 media in the strings of a text that begins like JSON and is none, as a cut body is. Without the document its
      # members are not known: the bytes, or a field that holds nothing else, say what it is.
      CUT_PAYLOAD = %r{(?:"([A-Za-z0-9_-]{1,64})"[ \t\r\n]*:[ \t\r\n]*)?"([A-Za-z0-9+/_=-]{16,})(?="|\z|\.\.\.)}
      def cut_media_edits(text)
        found = []
        position = 0
        to_char = nil
        while text.byteindex(CUT_PAYLOAD, position)
          match = $~
          start, stop = match.byteoffset(2)
          position = match.byteoffset(0)[1]
          name, payload = match[1], match[2]
          field = name && lossy_media_path?(name) && payload.length > MEDIA['unrecognized_base64_min_chars_exclusive']
          next unless field || magic?(payload)
          to_char ||= offset_maps(text)[1] unless text.ascii_only?
          found << [to_char ? to_char[start] : start, to_char ? to_char[stop] : stop, omitted(payload)]
        end
        found
      end
      # The media of a text: its data URIs and the media of its URLs.
      def text_media_edits(text, budget, framed)
        cut = text.lstrip.start_with?('{', '[')
        data = MAYBE_DATA.match?(text)
        edits = cut ? cut_media_edits(text) : []
        return edits unless data || text.include?('?')
        if framed && url_value?(text)
          edits.concat(url_media_edits(text, budget))
        else
          scan_text(TEXT, text, false).each do |start, _stop, kind, byte_start, byte_stop|
            token = text.byteslice(byte_start, byte_stop - byte_start)
            if kind == :data
              replacement = data_uri(token)
              edits << [start, start + token.length, replacement] if replacement
            else
              # Retain enclosing single quotes in prose without treating internal apostrophes as delimiters.
              token = token[0...-1] if byte_start.positive? && text.getbyte(byte_start - 1) == 39 && token.end_with?("'")
              url_media_edits(token, budget).each { |first, last, piece| edits << [start + first, start + last, piece] }
            end
          end
        end
        edits
      end

      SPELLING_MARKERS = /<redacted>|<omitted: (?:[0-9]+ base64 chars|media|data URI)>/
      EscapedView = Struct.new(:text, :source_at, :boundaries, :omissions, :markers)

      # source_at[k] is a character offset in the original spelling. Even a
      # surrogate pair advances the view by one; invalid escapes remain literal
      # but fence off matches. Byte offsets are used only at the codec boundary.
      def escaped_view(text, chars)
        markers = {}
        text.scan(SPELLING_MARKERS) { |marker| markers[$~.byteoffset(0).first] = marker }
        decoded = +''
        source_at = [0]; boundaries = []; omissions = []; source_markers = {}
        raw = text.b
        i = byte = 0
        while i < chars.size
          char = chars[i]
          if char == '\\'
            scalar, width = Codec.string_escape(raw, byte)
            if scalar
              decoded << scalar
              i += width; byte += width
              source_at << i
              next
            end
          elsif char == '<' && (marker = markers[byte])
            width = marker.bytesize
            source_markers[i] = marker
            omissions << i unless marker == REDACTED
          else
            decoded << char
            byte += char.bytesize; i += 1
            source_at << i
            next
          end
          # Every source character of a boundary is ASCII and stays in the view.
          at = source_at.length - 1
          boundaries << [at, at + width]
          decoded << raw.byteslice(byte, width)
          width.times { source_at << (i += 1) }
          byte += width
        end
        EscapedView.new(decoded, source_at, boundaries, omissions, source_markers)
      end

      # A literal search on bytes avoids walking a UTF-8 prefix to convert each
      # search offset. The decoded pass also needs occurrences inside earlier hits.
      def exact_hits(text, secret, overlap: false)
        bytes = text.b; needle = secret.b
        from = 0
        while (at = bytes.index(needle, from))
          yield at, at + needle.bytesize
          from = at + (overlap ? 1 : needle.bytesize)
        end
      end

      # Track only the furthest edit and replacement at each source start. A
      # forward walk over the positions merges overlaps without sorting hits;
      # adjacent edits remain distinct. No source index refers to edited text.
      class SourceEdits
        def initialize = (@at = {})
        def add(first, last, replacement)
          if (prev = @at[first])
            prev[0] = last if last > prev[0]
            prev[1] = REDACTED if replacement != prev[1]
          else
            @at[first] = [last, replacement]
          end
        end
        def empty? = @at.empty?
        def each_merged(length)
          left = right = replacement = nil
          (0..length).each do |at|
            next unless (edit = @at[at])
            if right && at < right
              right = edit[0] if edit[0] > right
              replacement = REDACTED if replacement != edit[1]
            else
              yield left, right, replacement if right
              left = at; right, replacement = edit
            end
          end
          yield left, right, replacement if right
        end
        def write(text, chars)
          return text if empty?
          out = +''; copied = 0
          each_merged(chars.length) do |first, last, replacement|
            out << Privacy.sub(chars, copied, first) << replacement
            copied = last
          end
          out << Privacy.sub(chars, copied, chars.length)
        end
      end

      def escaped_spelling_edits(view, plain, work, edits)
        owners = view.source_at
        to_char = nil
        ascii = view.text.ascii_only?
        plain.each do |secret|
          spend(work, view.text.bytesize + secret.bytesize)
          boundary = 0
          exact_hits(view.text, secret, overlap: true) do |first, last|
            spend(work, last - first)
            unless ascii
              to_char ||= offset_maps(view.text)[1]
              first = to_char[first]; last = to_char[last]
            end
            boundary += 1 while boundary < view.boundaries.length && view.boundaries[boundary][1] <= first
            next if boundary < view.boundaries.length && view.boundaries[boundary][0] < last
            edits.add(owners[first], owners[last], REDACTED)
          end
        end
        return unless view.text.include?('?') || MAYBE_DATA.match?(view.text)
        # The media of a URL that is written with escapes. Its credentials were read with the rest of the text.
        marker = 0
        scan_text(TEXT, view.text, false).each do |first, last, kind, byte, stop|
          next unless kind == :url && owners[last] - owners[first] > last - first
          token = view.text.byteslice(byte, stop - byte)
          token = token.delete_suffix("'") if byte.positive? && view.text.getbyte(byte - 1) == 39
          url_media_edits(token, work[2]).sort.each do |start, finish, replacement|
            left = owners[first + start]; right = owners[first + finish]
            marker += 1 while marker < view.omissions.length && view.omissions[marker] < left
            right = [right, view.omissions[marker]].min if marker < view.omissions.length
            edits.add(left, right, replacement) if left < right
          end
        end
      end

      # Check the raw fragment matcher's view of the *planned* output. A marker
      # is one item owning the entire source edit; omission items never match.
      # Keeping the endpoints lets a fragment extend an edit without rendering
      # or running the sanitizer a second time.
      def each_marker_fragment(chars, edits, markers, plain, work)
        spend(work, chars.length + 1)
        items = []; ends = [0]; tokens = []; cursor = 0
        keep = lambda do |stop|
          while cursor < stop
            marker = markers[cursor]
            if marker && cursor + marker.bytesize <= stop
              tokens << items.size if marker == REDACTED
              items << (marker == REDACTED ? nil : :omission)
              cursor += marker.bytesize
            else
              items << chars[cursor].ord
              cursor += 1
            end
            ends << cursor
          end
        end
        edits.each_merged(chars.length) do |first, last, replacement|
          keep.call(first)
          tokens << items.size if replacement == REDACTED
          items << (replacement == REDACTED ? nil : :omission)
          ends << last; cursor = last
        end
        keep.call(chars.length)
        return if tokens.empty?
        plain.each do |secret|
          size = secret.length
          spend(work, items.size + 4 * size + ((size * size) >> 6))
          codes = secret.codepoints
          table, full, accept = fragment_table(codes)
          token = 0
          items.each_with_index do |item, start|
            token += 1 while token < tokens.size && tokens[token] < start
            break if token == tokens.size
            next if tokens[token] >= start + size || !(item.nil? || item == codes.first)
            stop = match_end(items, start, table, full, accept, work, size)
            yield ends[start], ends[stop] if stop
          end
        end
      end

      # The known secrets and the media of URLs in one layer of JSON escapes. The caller owns the snapshot and catches
      # exhaustion at the value root.
      class EscapedBudget < PathBudget; end
      def export_text(text, secrets, budget)
        raise EscapedBudget if budget.work_spent?
        return text unless text.include?('\\')
        budget.spend(text.bytesize)
        chars = text.chars
        plain = normalized_secrets(secrets).plain
        view = escaped_view(text, chars)
        edits = SourceEdits.new
        work = [0, 0, budget]
        escaped_spelling_edits(view, plain, work, edits)
        if !edits.empty? && !plain.empty?
          extra = SourceEdits.new
          each_marker_fragment(chars, edits, view.markers, plain, work) { |first, last| extra.add(first, last, REDACTED) }
          unless extra.empty?
            extra.each_merged(chars.length) { |first, last, replacement| edits.add(first, last, replacement) }
            # One closure and one verification, never a retry to a fixed point.
            each_marker_fragment(chars, edits, view.markers, plain, work) { raise EscapedBudget }
          end
        end
        edits.write(text, chars)
      rescue Limit, MatchLimit
        raise EscapedBudget
      end

      def url_value?(value)
        return true if URL_VALUE.match?(value)
        return false unless value.match?(%r{\A(?:https?://|[/?])}i)
        base, question, parsed, hashmark, fragment = query_parts(value)
        return false if question.empty?
        # Mask only structurally framed data URIs to validate a whole URL. Never
        # let credential/audio redaction swallow prose or later URLs here.
        candidate = base + question + parsed.map do |name, equals, raw, _, decoded|
          raw = MEDIA['data_uri']['other_replacement'] if !equals.empty? && data_uri(decoded)
          name + equals + raw
        end.join('&') + hashmark + fragment
        candidate != value && URL_VALUE.match?(candidate)
      end
      # Four limits bound what the fragment matcher may do. Three are for one value:
      #   MATCH_ROUNDS - rounds over every secret that may still change the value;
      #   MATCH_STEPS  - automaton steps, in total;
      #   MATCH_WORK   - everything scanned, in total: each character of every scan of the text, every candidate
      #                  examined for every secret (and every character a membership test reads), the binary searches
      #                  over the candidates, the code points of every secret, the table and the bit masks built and
      #                  used for it, the output built for a replacement, and the automaton steps. Each amount is
      #                  charged BEFORE the work it pays for, so the charged total never exceeds the limit.
      # The fourth is for one span, that is, for every value scrubbed with one Budget:
      #   MATCH_SPAN_WORK - the same work, added up over all of those values (a value's work counts toward both its own
      #                  MATCH_WORK and this). Without it a span of max_nodes strings could cost that many times
      #                  MATCH_WORK.
      # Past a value's limit, the whole value becomes the placeholder; a fragment is never left behind. Past the
      # span's, that value and every later value of the span becomes the placeholder. A value that still changes in
      # the last round is replaced whole only if one more pass over it would change it again.
      MATCH_ROUNDS = 8
      MATCH_STEPS = 200_000
      MATCH_WORK = 16_000_000
      # What the matcher costs scales with the registry, not only with the text: a value that holds a placeholder is
      # read once for every registered secret (up to 1024), at the length of the secret, and each placeholder is
      # examined for every secret. A span with a full registry of long credentials and a few hundred placeholders in
      # its values can therefore reach this bound; the span of a few values with a few placeholders, and the largest
      # span without them, cannot: the text budget of a span is max_text_chars (4 MiB) and charges each string twice,
      # so a span holds about 2 MiB of text, and a value with one fragment next to a placeholder costs about 4 units a
      # character (12 million for 3 million characters), about 8 million for such a span. The bound is 32 million:
      # twice MATCH_WORK, so a single value can still use all of its own. Matching costs from 20 to 90 nanoseconds a
      # unit, so the bound caps the matching of one span at roughly one to three seconds on the host's thread.
      # Past it the value being matched and every later value of the span (and every later name in it) is the
      # placeholder. Privacy.snapshot scrubs a span's name, status text, resource and scope before its attributes, so
      # the span keeps its identity. The fallbacks that run only after the snapshot failed (Privacy.safe_metadata, with
      # one Budget for keys and one for values, and Privacy.recover_identity, with one for the name and one for the
      # resource) each use a Budget of their own, so the worst case for one span is five times this bound.
      MATCH_SPAN_WORK = 32_000_000
      class MatchLimit < StandardError; end

      # A secret learned after a span was captured, or one that overlaps another, can leave part of itself next to a
      # placeholder: two secrets that share their edges leave the rest of the longer one beside the placeholder of the
      # other, and a secret overlapped at both ends by others is left as its middle. Whatever the shape, an
      # occurrence of a secret in the text is the secret with any number of disjoint runs of its characters replaced
      # by placeholders (a placeholder may also reach past the secret's end). So a secret S is matched here as the
      # language "S, in which any non-empty substrings may be a placeholder": an automaton whose state is the position
      # in S and whose placeholder step moves to any later position. A match holds at least one placeholder and one
      # literal character, and is replaced by one placeholder. A replacement can complete a match for another secret
      # (a chain), so the secrets are applied again until nothing changes. Every round that changes something adds a
      # placeholder and removes characters, so the process ends; the limits above bound the work, and a
      # value that reaches any of them is replaced whole.
      def close_fragments(text, secrets, work = [0, 0, nil])
        return text unless text.include?(REDACTED)
        # work: characters and candidates scanned, automaton steps. The scan is rebuilt only after a change and then
        # serves the rest of the round, the next round, and the final check.
        scan = fragment_scan(text, work)
        MATCH_ROUNDS.times do
          changed = false
          secrets.each do |secret|
            replaced = replace_fragments(scan, secret, work)
            next if replaced.nil?
            text = replaced; changed = true
            scan = fragment_scan(text, work)
          end
          return text unless changed
        end
        secrets.any? { |secret| replace_fragments(scan, secret, work) } ? REDACTED : text
      rescue MatchLimit
        REDACTED
      end

      # Charges `amount` before the work it pays for; past the limit the work is never done.
      # `work` is [work, steps] of one value, with the span's Budget as a third item when there is one: the amount
      # is charged to the span as well.
      def spend(work, amount)
        raise MatchLimit if work[0] + amount > MATCH_WORK
        work[2]&.spend_work(amount)
        work[0] += amount
      end

      # The text as items (a character's code point, or nil for a placeholder), the placeholder positions, and the positions of
      # each character, so that one secret finds its candidate starts without reading the whole text.
      def fragment_scan(text, work)
        spend(work, text.length + 1)
        items = []
        parts = text.split(REDACTED, -1)
        parts.each_with_index do |part, index|
          items.concat(part.codepoints)
          items << nil unless index == parts.length - 1
        end
        tokens = []; positions = Hash.new { |hash, key| hash[key] = [] }
        items.each_with_index do |item, index|
          tokens << index if item.nil?
          positions[item] << index
        end
        [items, tokens, positions]
      end

      # `text` with every match of `secret` beside a placeholder replaced by one, or nil when there is none.
      def replace_fragments(scan, secret, work)
        items, tokens, positions = scan
        size = secret.length
        spend(work, tokens.length + 1)
        spend(work, 2 * size) # codepoints reads the whole secret, and so does the set of its characters below
        codes = secret.codepoints
        present = {}
        codes.each { |code| present[code] = true }
        listed = positions.fetch(codes[0], nil)
        starts = []
        second = codes[1]
        # Two binary searches per token, each at most one step more than the bits of the list's length.
        spend(work, 2 * tokens.length * (listed.length.bit_length + 1)) if listed
        tokens.each do |token|
          # A match that starts at the placeholder goes on with a character of the secret (or another placeholder).
          following = items[token + 1]
          if token + 1 >= items.length || following.nil?
            starts << token
          else
            starts << token if present.key?(following) # one hash lookup; the loop is charged above
          end
          next unless listed
          low = token - size + 1
          first = listed.bsearch_index { |index| index >= low }
          next unless first
          last = listed.bsearch_index { |index| index >= token } || listed.length
          spend(work, last - first + 1) # the window walk below
          (first...last).each do |at|
            following = items[listed[at] + 1]
            starts << listed[at] if following.nil? || following == second
          end
        end
        return nil if starts.empty?
        # One step per start, and one per character of the secret for the loop that builds the table. The table sets
        # bit `index` of one mask per distinct character, and both `1 << index` and the `|=` make a mask of at most
        # index / 64 + 1 words: at most 2 * (size + size * (size - 1) / 128) words in all, which 2 * size +
        # size * size / 64 covers.
        spend(work, starts.length + size + 2 * size + ((size * size) >> 6))
        table, full, accept = fragment_table(codes)
        output = []; cursor = 0; found = false
        starts.uniq.sort.each do |start|
          next if start < cursor
          stop = match_end(items, start, table, full, accept, work, size)
          next unless stop
          spend(work, start - cursor + 1)
          output.concat(items[cursor...start]); output << nil
          cursor = stop; found = true
        end
        return nil unless found
        spend(work, (items.length - cursor) + output.length + 1) # the final copy, then map and join of the whole output
        output.concat(items[cursor..])
        output.slice_when { |a, b| a.nil? != b.nil? }.map { |run| run.first.nil? ? REDACTED * run.length : run.pack('U*') }.join
      end

      def fragment_table(codes)
        table = Hash.new(0)
        codes.each_with_index { |code, index| table[code] |= 1 << index }
        [table, (1 << (codes.length + 1)) - 1, 1 << codes.length]
      end

      # The end of the longest match of the automaton from `start` that holds a placeholder and a literal, or nil.
      def match_end(items, start, table, full, accept, work, size)
        mask = 1; position = start; best = nil; token = false; literal = false
        # A step makes at most seven operations on masks of at most size + 1 bits (the placeholder branch: negate, and,
        # shift, subtract, complement, and, then the test against `accept`), each reading and writing at most
        # (size + 1) / 64 + 1 words; 8 words' worth covers them, plus one for the step itself.
        step = 1 + 8 * (((size + 1) >> 6) + 1)
        while mask != 0 && position < items.length
          work[1] += 1
          raise MatchLimit if work[1] > MATCH_STEPS
          spend(work, step)
          item = items[position]
          if item.nil?
            lowest = mask & -mask
            mask = full & ~((lowest << 1) - 1)
            token = true
          else
            mask = (mask & table[item]) << 1
            literal = true
          end
          position += 1
          best = position if token && literal && mask & accept != 0
        end
        best
      end

      # ---- Known secrets, as runs [start, stop] of a text ----
      # Every occurrence of a registered secret is found, overlapping ones too: what overlaps is one run and becomes one
      # placeholder; runs that only touch stay apart. An occurrence that holds a character of a placeholder already in the text
      # is none.
      def secret_runs(text, plain)
        bytes = text.b
        spans = []
        plain.each do |secret|
          last = nil
          exact_hits(bytes, secret, overlap: true) do |start, stop|
            if last && start < last[1] then last[1] = stop
            else spans << (last = [start, stop])
            end
          end
        end
        return spans if spans.empty?
        if bytes.include?(REDACTED)
          held = []
          exact_hits(bytes, REDACTED) { |start, _| held << start }
          spans.reject! do |start, stop|
            place = held.bsearch { |at| at >= start - REDACTED.length + 1 }
            place && place < stop
          end
        end
        unless text.ascii_only?
          to_char = offset_maps(text)[1]
          spans.map! { |start, stop| [to_char[start], to_char[stop]] }
        end
        spans
      end
      # The source runs of every registered secret matched on an escaped view (escaped_view), at every position, whose source
      # holds at least one escape. A match that holds a boundary is none.
      def escaped_runs(view, plain)
        found = []
        owners = view.source_at
        to_char = view.text.ascii_only? ? nil : offset_maps(view.text)[1]
        plain.each do |secret|
          boundary = 0
          exact_hits(view.text, secret, overlap: true) do |first, last|
            first, last = to_char[first], to_char[last] if to_char
            boundary += 1 while boundary < view.boundaries.length && view.boundaries[boundary][1] <= first
            next if boundary < view.boundaries.length && view.boundaries[boundary][0] < last
            found << [owners[first], owners[last]] if owners[last] - owners[first] > last - first
          end
        end
        found
      end
      # The text budget charge of the escaped spellings; exhaustion makes the whole exported value the placeholder.
      def charge_text(budget, amount)
        budget.spend(amount)
      rescue Limit
        raise EscapedBudget
      end

      # Every exported string. Its media, its credentials (CredentialRule) and the known secrets are read on the same text, each
      # as edits by position, and written once: where they overlap the whole is one placeholder, and a text without any stays as
      # it is, byte for byte. What is left of a secret beside a placeholder is closed last (see close_fragments). structured:
      # the text is a JSON document whose media was omitted member by member (see omit_media).
      def clean_string(value, secrets, budget = Budget.new, framed = true, structured = false)
        budget.spend(value.bytesize)
        # The span has used all the matching work it may: nothing more of it is read.
        return REDACTED if budget.work_spent?
        text = value.encode('UTF-8', invalid: :replace, undef: :replace)
        replacement = media_replacement(text, '', false, false, {}, framed)
        return replacement if replacement
        # Secrets are read as the registry reads them (invalid bytes become U+FFFD), never skipped for their bytes.
        plain = if secrets.instance_of?(NormalizedSecrets)
                  secrets.plain
                else
                  normalize_secrets(secrets).select { |secret| secret != REDACTED && !secret.include?(REDACTED) }
                end
        edits = CredentialRule.edits(text, plain.empty? ? nil : ->(source) { secret_runs(source, plain) })
        edits.concat(text_media_edits(text, budget, framed)) unless structured
        return text if edits.empty? && !text.include?(REDACTED)
        if !structured && !edits.empty? && !plain.empty? && text.include?('\\')
          # A secret whose escaped spelling another edit cuts is replaced whole with it.
          charge_text(budget, text.bytesize)
          escaped_runs(escaped_view(text, text.chars), plain).each { |start, stop| edits << [start, stop, REDACTED] }
        end
        close_fragments(CredentialRule.apply(text, edits), plain, [0, 0, budget])
      end
    end
  end
end
