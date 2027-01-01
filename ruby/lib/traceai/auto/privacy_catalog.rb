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
      # Catalog regexes are written for Python and JavaScript, where `$` without
      # a multiline flag is the end of the input. In Ruby it is the end of a
      # line, which would stop a private-key match at its first line break.
      def self.end_anchored(source)
        out = +''; in_class = false; escaped = false
        source.each_char do |char|
          if escaped
            escaped = false
          elsif char == '\\'
            escaped = true
          elsif in_class
            in_class = false if char == ']'
          elsif char == '['
            in_class = true
          elsif char == '$'
            out << '\\z'
            next
          end
          out << char
        end
        out
      end
      # The spec's patterns are Python regular expressions over str: `\s` is str.isspace, `\b` is a boundary between a
      # character that is alphanumeric (str.isalnum) or '_' and one that is not, and a case-insensitive class or letter i
      # also takes U+0130 and U+0131 (Python's simple case mapping; Ruby's case folding does not).
      PY_SPACE = '\\t\\n\\v\\f\\r\\x1c-\\x20\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000'
      PY_WORD = '[\\p{L}\\p{N}_]'
      def self.python_pattern(source, ignorecase)
        out = +''
        in_class = false
        index = 0
        while index < source.length
          char = source[index]
          if source[index, 6] == '[\\s\\S]'
            # Any character, whatever \s reads.
            out << '[\\s\\S]'
            index += 6
            next
          end
          if char == '\\'
            pair = source[index, 2]
            index += 2
            if pair == '\\s'
              out << (in_class ? '\\s' + PY_SPACE : '[' + PY_SPACE + ']')
            elsif pair == '\\b' && !in_class
              # The spec's patterns put \b only before a leading word character or after a trailing one.
              out << if index == 2 then '(?<!' + PY_WORD + ')'
                     elsif index == source.length then '(?!' + PY_WORD + ')'
                     else '(?:(?<=' + PY_WORD + ')(?!' + PY_WORD + ')|(?<!' + PY_WORD + ')(?=' + PY_WORD + '))'
                     end
            else
              out << pair
            end
            next
          end
          if in_class
            in_class = false if char == ']'
          elsif char == '['
            in_class = true
            out << char
            index += 1
            if source[index] == '^'
              out << '^'
              index += 1
            end
            out << '\\u0130\\u0131' if ignorecase
            next
          elsif ignorecase && (char == 'i' || char == 'I')
            out << '[iI\\u0130\\u0131]'
            index += 1
            next
          end
          out << char
          index += 1
        end
        end_anchored(out)
      end
      # Version 3: credential value shapes apply to text independently of any
      # name, after registered secrets. They only ever add redaction.
      VALUE_SHAPES = CATALOG['credentials'].fetch('value_shapes', []).map do |item|
        ignorecase = item['flags'].to_s.include?('i')
        # The JWT shape keeps its source: shape_byte_runs scans it exactly. Any other shape's leading \b is checked by
        # shape_byte_runs on the character before each match (a lookbehind over Unicode classes is slow in Onigmo).
        source = if item['regex'].start_with?('\\beyJ') then end_anchored(item['regex'])
                 elsif item['regex'].start_with?('\\b') then python_pattern(item['regex'][2..], ignorecase)
                 else python_pattern(item['regex'], ignorecase)
                 end
        Regexp.new(source, ignorecase ? Regexp::IGNORECASE : 0)
      end.freeze
      SHAPE_BOUNDARY = CATALOG['credentials'].fetch('value_shapes', []).map { |item| item['regex'].start_with?('\\b') }.freeze
      PY_WORD_CHAR = /\A[\p{L}\p{N}_]\z/
      def self.jwt_shape?(shape) = shape.source.start_with?('\\beyJ')
      # Whether the character that ends at byte offset stop is a word character of the spec's \b.
      def self.word_before?(text, stop)
        return false unless stop.positive?
        start = stop - 1
        start -= 1 while start.positive? && (text.getbyte(start) & 0xC0) == 0x80
        PY_WORD_CHAR.match?(text.byteslice(start, stop - start))
      end
      # The JWT shape is scanned exactly, in time linear in the text. Its character
      # classes exclude ".", so each segment is one maximal run of [A-Za-z0-9_-]
      # and a match is fully determined by three consecutive dot-separated segments
      # of a run of [A-Za-z0-9_.-]: "eyJ" at a word boundary in the first segment
      # with 8 or more characters after it, then two segments of 8 or more. Each
      # segment is examined as a first segment at most once, so repeated starts
      # such as "eyJ-" * N are never rescanned. A token ends where its third
      # segment ends, whatever the segment lengths.
      JWT_RUN = /[A-Za-z0-9_.-]+/.freeze
      # Offset of the leftmost start of a token inside the first segment, or nil.
      def self.jwt_start(segment, boundary_at_zero)
        found = segment.index('eyJ')
        while found
          return nil if segment.length - found - 3 < 8
          return found if found.zero? ? boundary_at_zero : segment.getbyte(found - 1) == 45
          found = segment.index('eyJ', found + 1)
        end
        nil
      end
      # The byte runs [start, stop] of a value shape's matches in text, left to right, not overlapping.
      def self.shape_byte_runs(shape, text)
        runs = []
        if jwt_shape?(shape)
          position = 0
          while text.byteindex(JWT_RUN, position)
            base, stop = $~.byteoffset(0)
            run = $~[0]
            position = stop
            next unless run.include?('eyJ') && run.count('.') >= 2
            boundary = run.start_with?('eyJ') && !word_before?(text, base)
            segments = run.split('.', -1)
            offsets = []
            offset = 0
            segments.each { |segment| offsets << offset; offset += segment.length + 1 }
            index = 0
            while index + 2 < segments.length
              if segments[index].length >= 11 && segments[index + 1].length >= 8 && segments[index + 2].length >= 8 &&
                 (start = jwt_start(segments[index], !index.zero? || boundary))
                runs << [base + offsets[index] + start, base + offsets[index + 2] + segments[index + 2].length]
                index += 3
              else
                index += 1
              end
            end
          end
          return runs
        end
        boundary = SHAPE_BOUNDARY[VALUE_SHAPES.index { |item| item.equal?(shape) } || 0]
        position = 0
        while text.byteindex(shape, position)
          start, stop = $~.byteoffset(0)
          if boundary && word_before?(text, start)
            # No boundary here: the search goes on from the next character, as the spec's regular expression would.
            step = 1
            step += 1 while start + step < text.bytesize && (text.getbyte(start + step) & 0xC0) == 0x80
            position = start + step
            next
          end
          runs << [start, stop]
          position = stop > start ? stop : start + 1
        end
        runs
      end
      def self.shape_gsub(shape, text)
        runs = shape_byte_runs(shape, text)
        return text if runs.empty?
        out = +''
        copied = 0
        runs.each do |start, stop|
          out << text.byteslice(copied, start - copied) << REDACTED
          copied = stop
        end
        out << text.byteslice(copied, text.bytesize - copied)
      end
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
      # The sole credential-name predicate, including ancestry and catalog-pinned
      # metric exclusions. Contextual exclusions apply only if the catalog lists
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
      # credential? at an export site: the name's depth budget first.
      def credential_name?(name)
        path_budget(name)
        credential?(name)
      end
      SIGNED = CATALOG['signed_url']['parameters'].map { |name| normalize(name) }.freeze
      def query_credential?(name)
        SIGNED.include?(normalize(name)) || (CATALOG['signed_url']['also_match_credential_patterns'] && credential?(name))
      end
      def query_name?(name) = SIGNED.include?(normalize(name)) || credential_name?(name)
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
      def magic?(value)
        return false unless BASE64.match?(value)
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
        encoded = BASE64.match?(value)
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
      # ---- The shared privacy spec v4 text rules (spec/auto-instrumentation/generate_privacy_fixtures.py, class Reference) ----
      # Positions are character indices. The pair rule reads the text as an array of characters, so every index is O(1)
      # whatever the text holds; regular expressions run on the string at byte offsets (String#byteindex).
      def self.chars_of(source) = source.unpack('U*').map { |code| [code].pack('U') }.freeze
      def self.set_of(source) = chars_of(source).to_h { |char| [char, true] }.freeze
      def self.code_set(codes) = codes.to_h { |code| [[code].pack('U'), true] }.freeze
      # Python's str.isspace.
      ISSPACE = code_set([*9..13, *28..32, 0x85, 0xA0, 0x1680, *0x2000..0x200A, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000])
      # Java's Character.isWhitespace: no U+0085 and none of the no-break spaces U+00A0, U+2007 and U+202F.
      JAVA_SPACE = code_set([*9..13, *28..32, 0x1680, *0x2000..0x2006, *0x2008..0x200A, 0x2028, 0x2029, 0x205F, 0x3000])
      PAIR_NAME_CHARS = set_of('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-[]')
      PAIR_NAME_START = set_of('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_')
      PAIR_PADDING_FOLLOWERS = set_of("= \t\n\v\f\r,;)]}\"'")
      PAIR_LIST_HEADERS = %w[cookie setcookie authorization proxyauthorization].to_h { |name| [name, true] }.freeze
      # A bounded name (a pair name, a quoted name, a --name, a name after a '?') is read through its last NAME_CAP
      # characters; a name that runs on past that window is undecided and its pair is replaced.
      NAME_CAP = 128
      QUESTION_CAP = 8
      GAP_CAP = 8
      ESCAPED_QUOTE = '\\"'
      ENTITY_QUOTE = '&quot;'
      PATH_PAIR_SEPARATORS = set_of(';,&')
      ENCODED_SPACES = %w[20 09 0A 0B 0C 0D].to_h { |hex| [hex, true] }.freeze
      ENCODED_NBSP = '%C2%A0'
      JSON_SPACE_ESCAPES = set_of('tnrfb')
      HEX_DIGITS = set_of('0123456789abcdefABCDEF')
      JAVA_FINAL_TERMINATORS = ["\r\n", "\n", "\r", "\u0085", "\u2028", "\u2029"].freeze
      LINE_BREAKS = set_of("\n\r\u0085\u2028\u2029\f\v")
      OPEN_BRACKETS = set_of('([{')
      CLOSE_BRACKETS = set_of(')]}')
      VALUE_BREAKS = set_of(",;\n\r")
      JSON_SCALAR_CHARS = set_of('0123456789+-.eEtrufalsn')
      JSON_SCALAR_ENDS = set_of(",}] \t\r\n")
      JSON_MEMBER_ENDS = set_of(',}]')
      JSON_NUMBER = /\A-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\z/
      USERINFO_STOPS = set_of("/?# \t\r\n")
      BASE64_LINE = set_of('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_=-')
      BASE64_ALPHABET = set_of('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_-')
      BASE64_INDEX = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'.each_char.with_index.to_h.merge('-' => 62, '_' => 63).freeze
      PERCENT_ESCAPE = /%[0-9A-Fa-f]{2}/
      NAME_CONTENT = /[\p{L}\p{N}_]/
      USERINFO = %r{\A(https?://)[^\s/@]+:[^\s/@]+@}i
      # The value shapes as read at a --name's value start: the leading word boundary is dropped and the match is anchored there.
      WORD_SHAPES = CATALOG['credentials'].fetch('value_shapes', []).map do |item|
        source = item['regex'].start_with?('\\b') ? item['regex'][2..] : item['regex']
        ignorecase = item['flags'].to_s.include?('i')
        Regexp.new('\\G(?:' + python_pattern(source, ignorecase) + ')', ignorecase ? Regexp::IGNORECASE : 0)
      end.freeze

      # Python slicing and searching over a character array.
      def sub(t, from, to)
        to = t.length if to > t.length
        from < to ? t[from...to].join : ''
      end
      def starts?(t, text, at)
        return false if at.negative? || at + text.length > t.length
        index = 0
        while index < text.length
          return false unless t[at + index] == text[index]
          index += 1
        end
        true
      end
      def find(t, text, from, to = t.length)
        to = t.length if to > t.length
        at = from
        while at + text.length <= to
          return at if t[at] == text[0] && starts?(t, text, at)
          at += 1
        end
        -1
      end
      def rfind(t, text, from, to)
        to = t.length if to > t.length
        at = to - text.length
        while at >= from
          return at if t[at] == text[0] && starts?(t, text, at)
          at -= 1
        end
        -1
      end
      def encoded_equals?(t, at) = t[at] == '%' && t[at + 1] == '3' && (t[at + 2] == 'D' || t[at + 2] == 'd')
      def space?(char) = ISSPACE.key?(char)
      def dashes_space?(char) = ISSPACE.key?(char) && !LINE_BREAKS.key?(char)
      def code_space?(hex) = ISSPACE.key?([hex.to_i(16)].pack('U'))
      def hex4?(text) = text.length == 4 && text.each_char.all? { |char| HEX_DIGITS.key?(char) }

      # Whether another pair starts at start (pair_value_end's boundary look): one bounded forward read.
      def next_pair?(t, start, spaced)
        length = t.length
        i = start
        if spaced
          i += 1 while i < length && (t[i] == ' ' || t[i] == "\t") && i - start <= 8
          return false if i - start > 8
        end
        dashes = i
        i += 1 while i < length && t[i] == '-' && i - dashes <= 2
        return false if i - dashes > 2 || i >= length || !PAIR_NAME_START.key?(t[i])
        name = i
        i += 1
        i += 1 while i < length && PAIR_NAME_CHARS.key?(t[i]) && i - name < 128
        return false if i < length && PAIR_NAME_CHARS.key?(t[i])
        if spaced
          gap = i
          i += 1 while i < length && t[i] == ' ' && i - gap <= 8
          return false if i - gap > 8
        end
        return false if i >= length
        return true if t[i] == ':'
        return false unless t[i] == '='
        rest = i + 1
        !(rest >= length || PAIR_PADDING_FOLLOWERS.key?(t[rest]) ||
          (length - rest <= 2 && JAVA_FINAL_TERMINATORS.include?(sub(t, rest, length))))
      end

      # The true end of a name=value value: a pair boundary with no bracket open, or the end of the text.
      #
      # limit (the escaped-separator sweep, the sweep's linear bound): the read never scans past limit, and returns min(true end, limit). Every scan
      # goes forward and returns limit when it reaches limit with no return; a lookahead (next_pair?) still reads the whole text.
      # With limit = t.length (the default, and every base-pass call) the read is the read without a limit.
      def pair_value_end(t, start, limit = t.length)
        return limit if start >= limit
        if starts?(t, '-----BEGIN', start)
          stop = find(t, '-----END', start, limit)
          return limit if stop.negative?
          close = find(t, '-----', stop + 8, limit)
          return close.negative? ? limit : close + 5
        end
        first = t[start]
        i = start
        if first == '"' || first == "'"
          i = start + 1
          i += (t[i] == '\\' ? 2 : 1) while i < limit && t[i] != first
          return limit if i >= limit
          i += 1
        end
        depth = 0
        while i < limit
          char = t[i]
          if OPEN_BRACKETS.key?(char)
            depth += 1
          elsif CLOSE_BRACKETS.key?(char)
            depth = [depth - 1, 0].max
          elsif depth.zero?
            return i if VALUE_BREAKS.key?(char) && next_pair?(t, i + 1, true)
            return i if char == ' ' && next_pair?(t, i + 1, false)
          end
          i += 1
        end
        limit
      end

      # The width of the encoded whitespace (a percent escape or a JSON string escape) that ends at stop, or 0.
      def encoded_space_width(t, stop, floor)
        return 3 if stop - 3 >= floor && t[stop - 3] == '%' && ENCODED_SPACES.key?(sub(t, stop - 2, stop).upcase)
        return 6 if stop - 6 >= floor && t[stop - 6] == '%' && sub(t, stop - 6, stop).upcase == ENCODED_NBSP
        width = 0
        if stop - 2 >= floor && t[stop - 2] == '\\' && JSON_SPACE_ESCAPES.key?(t[stop - 1])
          width = 2
        elsif stop - 6 >= floor && t[stop - 6] == '\\' && t[stop - 5] == 'u' && hex4?(digits = sub(t, stop - 4, stop)) && code_space?(digits)
          width = 6
        end
        return 0 if width.zero?
        slashes = 1
        slashes += 1 while stop - width - slashes >= floor && t[stop - width - slashes] == '\\'
        slashes.odd? ? width : 0
      end

      # The start of the gap (whitespace and encoded whitespace, in any order) that ends at stop.
      def gap_start(t, stop, floor)
        while stop > floor
          if space?(t[stop - 1])
            stop -= 1
            next
          end
          width = encoded_space_width(t, stop, floor)
          break if width.zero?
          stop -= width
        end
        stop
      end

      def escape_before?(t, stop, floor)
        stop - 3 >= floor && t[stop - 3] == '%' && HEX_DIGITS.key?(t[stop - 2]) && HEX_DIGITS.key?(t[stop - 1])
      end

      # A name that ends at a percent escape, read back over name characters and escapes and decoded once:
      # [decoded, undecided], or nil when the name does not end at an escape.
      def escaped_name(t, name_start, name_end, floor)
        ends_at_escape = escape_before?(t, name_end, floor) && !encoded_equals?(t, name_end - 3)
        double = name_start > floor && escape_before?(t, name_start, floor) && sub(t, name_start - 2, name_start) == '25'
        return nil unless ends_at_escape || double
        start = name_end
        while start > floor && name_end - start < NAME_CAP
          if escape_before?(t, start, floor)
            break if encoded_equals?(t, start - 3)
            start -= 3
          elsif PAIR_NAME_CHARS.key?(t[start - 1])
            start -= 1
          else
            break
          end
        end
        overflow = name_end - start >= NAME_CAP && start > floor && (PAIR_NAME_CHARS.key?(t[start - 1]) || escape_before?(t, start, floor))
        decoded = decode_percent(sub(t, start, name_end))
        [decoded, overflow || PERCENT_ESCAPE.match?(decoded) || !NAME_CONTENT.match?(decoded)]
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

      def substitute(pattern, text, data_only)
        out = +''
        copied = 0
        scan_text(pattern, text, data_only).each do |start, _stop, kind, byte_start, byte_stop|
          out << text.byteslice(copied, byte_start - copied)
          out << yield(text.byteslice(byte_start, byte_stop - byte_start), kind, start, byte_start)
          copied = byte_stop
        end
        out << text.byteslice(copied, text.bytesize - copied)
      end

      def data_text(value) = substitute(DATA, value, true) { |uri, _kind, _start, _byte| data_uri(uri) || uri }

      # Whether the encoded whitespace of width at start stands for a control character.
      def encoded_control?(t, start, width)
        return width == 3 && sub(t, start + 1, start + 3) != '20' if t[start] == '%'
        return true if width == 2
        code = sub(t, start + 2, start + 6).to_i(16)
        code < 0x20 || code.between?(0x7F, 0x9F)
      end

      # The width of the pair separator at k ('=', a ':' that does not open "://", %3D or %3d), or 0.
      def separator_at(t, k)
        char = t[k]
        return 1 if char == '=' || (char == ':' && !(t[k + 1] == '/' && t[k + 2] == '/'))
        encoded_equals?(t, k) ? 3 : 0
      end

      # the last character of a JSON-escaped '=' or ':' (after its backslash run and "u003"), any hex case.
      ESCAPED_SEPARATOR_TAILS = set_of('dDaA')

      # the width of a JSON-escaped '=' or ':' that starts at i, or 0. The separator is a run of one or more backslashes
      # (JSON escaping at any nesting depth) followed by the five characters "u003" and d, D, a or A; the width is the run and those
      # five characters. Only the sweep reads it (sweep, run on each final exported string); separator_at, line_starts_pair?,
      # dashes_separator?, data_uri_end and consumed_end never do. Unlike ':', an escaped ':' before "//" is a separator too (it can
      # only over-redact).
      def escaped_separator_width(t, i)
        j = i
        j += 1 while j < t.length && t[j] == '\\'
        return 0 unless j > i && t[j] == 'u' && t[j + 1] == '0' && t[j + 2] == '0' && t[j + 3] == '3' &&
                        ESCAPED_SEPARATOR_TAILS.key?(t[j + 4])
        j - i + 5
      end

      # limit: see pair_value_end (min(value end, limit)).
      def separator_value_end(t, k, size, limit = t.length)
        value = k + size
        value += 1 while value < t.length && value - k - size < 8 && t[value] == ' '
        name = k
        name -= 1 while name.positive? && k - name < NAME_CAP && PAIR_NAME_CHARS.key?(t[name - 1])
        if PAIR_LIST_HEADERS.key?(normalize(sub(t, name, k)))
          value += 1 while value < limit && t[value] != "\n" && t[value] != "\r"
          return [value, limit].min
        end
        pair_value_end(t, value, limit)
      end

      # No rule leaves an '=', ':' or %3D unread at the end of the text it consumed: while t[start...stop] ends at a separator
      # that is a credential or undecided pair, the replacement runs on to that pair's value end.
      # limit (the escaped-separator sweep, the sweep's linear bound): the result is min(consumed end, limit). Once stop reaches a limit below the
      # text's length the read stops there, and each pair end decide reads is itself bounded by limit. With limit = t.length (the
      # default, and every base-pass call) the read is the read without a limit.
      def consumed_end(t, start, stop, decide, limit = t.length)
        while stop > start
          return limit if limit < t.length && stop >= limit
          if (t[stop - 1] == '=' || t[stop - 1] == ':') && separator_at(t, stop - 1).positive?
            size = 1
          elsif stop - 3 >= start && separator_at(t, stop - 3) == 3
            size = 3
          else
            return stop
          end
          stop_at = decide.call(stop - size, size, start, true, limit)
          return stop if stop_at <= stop
          stop = stop_at
        end
        stop
      end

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

      def dashes_separator?(t, start)
        start < t.length && (t[start] == '=' || t[start] == ':' || encoded_equals?(t, start))
      end

      # 2 for "--", 1 for a single dash and a name start, else 0.
      def flag_dashes(t, i)
        return 2 if t[i] == '-' && t[i + 1] == '-'
        t[i] == '-' && PAIR_NAME_START.key?(t[i + 1]) ? 1 : 0
      end

      def readable_gap?(t, start, stop)
        return false if stop - start > GAP_CAP
        (start...stop).all? { |k| t[k] == ' ' }
      end

      def quote_before(t, stop)
        return ENTITY_QUOTE if stop >= ENTITY_QUOTE.length && starts?(t, ENTITY_QUOTE, stop - ENTITY_QUOTE.length)
        return nil if stop < 1 || (t[stop - 1] != '"' && t[stop - 1] != "'")
        if t[stop - 1] == '"'
          slashes = 0
          slashes += 1 while stop - 2 - slashes >= 0 && t[stop - 2 - slashes] == '\\' && slashes < NAME_CAP
          return ESCAPED_QUOTE if slashes.odd?
        end
        t[stop - 1]
      end

      # A quoted name that ends, after a gap, before the separator at colon: [opening, quote, close, overflow], or nil.
      def json_name(t, colon)
        stop = gap_start(t, colon, 0)
        quote = quote_before(t, stop)
        return nil if quote.nil? || (quote.length == 1 && stop < 3)
        close = stop - quote.length
        floor = [0, close - 130].max
        opening = rfind(t, quote, floor, close)
        return [opening, quote, close, !readable_gap?(t, stop, colon)] if opening >= 0
        floor.positive? ? [-1, quote, close, true] : nil
      end

      # limit: see pair_value_end (min(string end, limit)).
      def json_string_end(t, start, limit = t.length)
        quote = t[start]
        i = start + 1
        while i < limit
          if t[i] == '\\'
            i += 2
            next
          end
          return i + 1 if t[i] == quote
          i += 1
        end
        limit
      end

      # memo (the escaped-separator sweep, the sweep only): [from, stop] of the last JSON whitespace run read, so a run is read once however many
      # values end before it.
      def json_member_boundary?(t, stop, memo = nil)
        if memo && memo[0] <= stop && stop <= memo[1]
          stop = memo[1]
        else
          from = stop
          stop += 1 while stop < t.length && JAVA_SPACE.key?(t[stop])
          memo[0], memo[1] = from, stop if memo
        end
        stop >= t.length || JSON_MEMBER_ENDS.key?(t[stop])
      end

      # limit: see pair_value_end (min(string end, limit)).
      def escaped_string_end(t, start, limit = t.length)
        length = t.length
        i = start + ESCAPED_QUOTE.length
        inner_escape = false
        while i < limit
          if t[i] == '\\' && i + 1 < length
            outer = t[i + 1]
            i += 2
            if inner_escape
              inner_escape = false
            elsif outer == '\\'
              inner_escape = true
            elsif outer == '"'
              return [i, limit].min
            end
          else
            i += 1
            inner_escape = false
          end
        end
        limit
      end

      # limit: see pair_value_end (min(string end, limit)).
      def entity_string_end(t, start, limit = t.length)
        size = ENTITY_QUOTE.length
        i = start + size
        while i < limit
          if t[i] == '\\'
            i += 1 + (starts?(t, ENTITY_QUOTE, i + 1) ? size : 1)
          elsif starts?(t, ENTITY_QUOTE, i)
            return [i + size, limit].min
          else
            i += 1
          end
        end
        limit
      end

      # The end of the value of a quoted credential name: (a) a quoted string at its closing quote, (b) a number, true,
      # false or null before ',', '}', ']' or the end, (c) anything else to the true value end (the line end for a list header).
      # limit and memo (the escaped-separator sweep, the sweep's linear bound): see pair_value_end and json_member_boundary?. A scalar run that
      # reaches a limit below the text's length gives limit: its characters are no line break, quote, bracket, break or
      # space, so no case can end the value before limit.
      def json_value_end(t, start, list_header = false, quote = '"', limit = t.length, memo = nil)
        length = t.length
        return [start, limit].min if start >= length || start >= limit
        return entity_string_end(t, start, limit) if quote == ENTITY_QUOTE && starts?(t, ENTITY_QUOTE, start)
        return escaped_string_end(t, start, limit) if quote == ESCAPED_QUOTE && starts?(t, ESCAPED_QUOTE, start)
        return json_string_end(t, start, limit) if t[start] == '"' || t[start] == "'"
        stop = start
        stop += 1 while stop < limit && JSON_SCALAR_CHARS.key?(t[stop])
        return limit if limit < length && stop >= limit
        if (stop >= length || JSON_SCALAR_ENDS.key?(t[stop])) && json_member_boundary?(t, stop, memo)
          scalar = sub(t, start, stop)
          return stop if %w[true false null].include?(scalar) || JSON_NUMBER.match?(scalar)
        end
        if list_header
          start += 1 while start < limit && t[start] != "\n" && t[start] != "\r"
          return start
        end
        pair_value_end(t, start, limit)
      end

      # A credential name for the pair rule, with the command-line and bracket spellings undone first.
      def pair_name?(name)
        return false if name.empty?
        stripped = name.sub(/\A-+/, '')
        stripped = stripped[1..] if stripped.start_with?('D') && stripped.length > 1 && name.start_with?('-D')
        stripped = stripped.tr('[]', '..')
        !stripped.empty? && (credential_name?(stripped) || credential_name?(name))
      end

      # The separator branch's decision for the separator (of size) at i: [pair, name, overflow].
      def separator_pair(t, i, size, floor, credential)
        name_end = gap_start(t, i, floor)
        readable = readable_gap?(t, name_end, i)
        name_start = name_end
        while name_start > floor && name_end - name_start < NAME_CAP && PAIR_NAME_CHARS.key?(t[name_start - 1]) &&
              !escape_before?(t, name_start, floor)
          name_start -= 1
        end
        overflow = name_end - name_start >= NAME_CAP && name_start > floor && PAIR_NAME_CHARS.key?(t[name_start - 1]) &&
                   !escape_before?(t, name_start, floor)
        raw = sub(t, name_start, name_end)
        path_budget(raw) if overflow
        escaped = overflow ? nil : escaped_name(t, name_start, name_end, floor)
        pair = (name_end - name_start >= 2 && (overflow || !readable || credential.call(raw))) ||
               (!escaped.nil? && (escaped[1] || !readable || credential.call(escaped[0])))
        [pair ? true : false, escaped ? escaped[0] : raw, overflow]
      end

      # Whether another flag starts at start: a "--", or a single-dash full credential name, plain whitespace and more text.
      def flag_ahead?(t, start, credential)
        dashes = flag_dashes(t, start)
        return dashes == 2 if dashes != 1
        stop = start + 1
        stop += 1 while stop < t.length && PAIR_NAME_CHARS.key?(t[stop]) && stop - start <= NAME_CAP
        return false if stop - start < 3 || stop - start > NAME_CAP || stop >= t.length || !space?(t[stop])
        after = stop
        after += 1 while after < t.length && space?(t[after])
        after < t.length && credential.call(sub(t, start, stop)) ? true : false
      end

      # Whether the line read fresh at start begins with a pair, by any rule, or another flag.
      def line_starts_pair?(t, start, credential)
        length = t.length
        k = -1
        [ENTITY_QUOTE, ESCAPED_QUOTE, '"', "'"].each do |quote|
          next unless starts?(t, quote, start)
          close = find(t, quote, start + quote.length, [length, start + quote.length + 130].min)
          return false if close.negative?
          k = close + quote.length
          break
        end
        if k.negative?
          return true if flag_ahead?(t, start, credential)
          name = start
          name += 1 while name < length && t[name] == '-' && name - start < 2
          k = name
          while k < length && k - name < NAME_CAP
            if PAIR_NAME_CHARS.key?(t[k])
              k += 1
            elsif k + 3 <= length && escape_before?(t, k + 3, k) && !encoded_equals?(t, k) && encoded_space_ahead(t, k).zero?
              k += 3
            else
              break
            end
          end
          return false if k == name
        end
        while k < length && (dashes_space?(t[k]) || encoded_space_ahead(t, k).positive?)
          width = encoded_space_ahead(t, k)
          k += width.positive? ? width : 1
        end
        k < length && separator_at(t, k).positive?
      end

      # The credential pair rule, one left-to-right pass linear in the text. The value of every credential-named name=value,
      # name: value, "name": value, quoted name with '=', --name value and -name value runs to its true end and becomes the
      # placeholder; so does the user information of scheme://user:password@host. skip holds the spans [start, stop,
      # omission] the URL catalog replaced in a whole URL value: a pair whose value starts in a placeholder span is left as
      # the catalog wrote it; an omission span shields nothing.
      #
      # The pair rule is the base pass alone, as at base. The escaped separators are read by the sweep (sweep), which
      # runs once on each final exported string after every other export step (Privacy.emit), never inside the pair rule.
      PAIR_TRIGGERS = /[:=%-]/
      # The sweep's triggers: every backslash (a write can leave the read inside a backslash run, as the reference reads it).
      SWEEP_TRIGGERS = /\\/
      # The marker the sweep never writes over or splits: an omission marker ('<omitted', no colon). A sweep value that would
      # reach one stops right before it, and one that starts at one is not written. There is no stop at the placeholder: a
      # value that starts at or runs into '<redacted>' is replaced, the placeholder with it.
      SWEEP_MARKERS = /<omitted/
      # JSON whitespace, read after the close quote of the JSON string a document sweep value lies in.
      SWEEP_JSON_SPACES = set_of(" \t\n\r")
      def pair_rule(text, skip = [])
        pair_pass(text, skip, false)
      end

      # the sweep of one final exported string, after every base step: a JSON-escaped separator (a backslash run and
      # u003d, u003D, u003a or u003A: escaped_separator_width) is read as a pair separator, so one pass hides the value of a
      # credential pair written with an escaped '=' or ':'. It only replaces spans of its input with the placeholder, never
      # touching an omission marker, so its output hides at least what its input hides. document is true when the string is
      # the final text of a value parsed as a JSON object or array: each value then stops at the close quote of the JSON string
      # it lies in, and a JSON string that is an object key is not written, so the document stays valid JSON with the same keys.
      def sweep(text, document = false)
        pair_pass(text, [], true, document)
      end

      # One pass of the pair rule. sweep is false for the base pass (pair_rule). sweep is true for the sweep (the escaped-separator sweep, see
      # sweep): every base branch is off, and at each JSON-escaped separator the quoted '=' branch (after a quoted name that is
      # a credential or undecided pair) or else the separator branch runs with the separator's width, exactly as for %3D, and
      # its value end is read up to the sweep's end rule (sweep_bound), computed first.
      def pair_pass(text, skip, sweep, document = false, &edit)
        t = text.chars
        length = t.length
        out = nil
        copied = 0
        known = {}
        i = 0
        dashes_colon = -1
        ascii = text.ascii_only?
        byte_offsets = marks = nil
        space_next = -1
        skip = skip.reject { |span| span[2] }
        starts = skip.map(&:first)
        credential = ->(name) { known.key?(name) ? known[name] : (known[name] = pair_name?(name)) }
        skipped = lambda do |position|
          k = (starts.bsearch_index { |start| start > position } || starts.length) - 1
          k >= 0 && position < skip[k][1] ? skip[k][1] : -1
        end
        quoted_pair = lambda do |quoted|
          opening, quote, close, overflow = quoted
          name = opening.negative? ? '' : sub(t, opening + quote.length, close)
          letters = name.unpack('U*').map! { |code| [code].pack('U') }
          plain = letters.length
          plain -= 1 while plain.positive? && PAIR_NAME_CHARS.key?(letters[plain - 1]) && !escape_before?(letters, plain, 0)
          escaped = opening >= 0 ? escaped_name(letters, plain, letters.length, 0) : nil
          [(overflow || credential.call(name) || (!escaped.nil? && (escaped[1] || credential.call(escaped[0])))) ? true : false, name]
        end
        # limit (the escaped-separator sweep, the sweep's linear bound; see pair_value_end): each value end below is min(value end, limit). The base
        # pass calls them without one (limit = length), which is the read without a limit.
        member_memo = sweep ? [-1, -1] : nil
        equals_value_end = lambda do |k, size, name, limit = length|
          value = k + size
          value += 1 while value < length && value - k - size < 8 && t[value] == ' '
          if PAIR_LIST_HEADERS.key?(normalize(name))
            value += 1 while value < limit && t[value] != "\n" && t[value] != "\r"
            next [value, limit].min
          end
          pair_value_end(t, value, limit)
        end
        decide = lambda do |k, size, floor, read_end, limit = length|
          quoted = json_name(t, k)
          if quoted && quoted[0] >= floor
            pair, name = quoted_pair.call(quoted)
            if size == 1 && t[k] == ':'
              next -1 unless pair
              next k unless read_end
              value = k + 1
              value += 1 while value < limit && JAVA_SPACE.key?(t[value])
              next json_value_end(t, value, PAIR_LIST_HEADERS.key?(normalize(name)), quoted[1], limit, member_memo)
            end
            next(read_end ? equals_value_end.call(k, size, name, limit) : k) if pair
          end
          next -1 unless separator_pair(t, k, size, floor, credential)[0]
          read_end ? separator_value_end(t, k, size, limit) : k
        end
        quoted_equals = lambda do |k|
          quoted = k.positive? ? json_name(t, k) : nil
          !quoted.nil? && quoted_pair.call(quoted)[0]
        end
        word_end = lambda do |from, value|
          value_end = word = value
          if t[value] == '"' || t[value] == "'"
            value_end = value + 1
            value_end += (t[value_end] == '\\' ? 2 : 1) while value_end < length && t[value_end] != t[value]
            value_end = word = [length, value_end + 1].min
          end
          shape_end = value
          unless WORD_SHAPES.empty?
            byte = ascii ? value : (byte_offsets ||= offset_maps(text)[0])[value]
            WORD_SHAPES.each do |shape|
              next unless text.byteindex(shape, byte)
              stop = $~.byteoffset(0)[1]
              stop = ascii ? stop : value + text.byteslice(byte, stop - byte).length
              shape_end = stop if stop > shape_end
            end
          end
          first = last = -1
          while value_end < length && (value_end < shape_end || !space?(t[value_end]))
            size = value_end >= word ? separator_at(t, value_end) : 0
            if size.positive? && decide.call(value_end, size, from, false) >= 0
              first = value_end if first.negative?
              last = value_end
            end
            value_end += 1
          end
          ahead = value_end
          while ahead < length && (dashes_space?(t[ahead]) || encoded_space_ahead(t, ahead).positive?)
            width = encoded_space_ahead(t, ahead)
            ahead += width.positive? ? width : 1
          end
          if ahead > value_end && ahead < length && separator_at(t, ahead).positive? &&
             decide.call(ahead, separator_at(t, ahead), from, false) >= 0
            first = ahead if first.negative?
            last = ahead
          end
          [first, last].uniq.reject(&:negative?).sort.each do |k|
            value_end = [value_end, decide.call(k, separator_at(t, k), from, true)].max
          end
          consumed_end(t, from, value_end, decide)
        end

        # The sweep's end rule, as a bound computed before any value end is read: the bound of a sweep value that
        # starts at `from`, or -1 when nothing is written. (a) document only: the value stops at the close quote of the JSON
        # string it lies in (the first '"' from `from` with no backslash escaping it); when that string is an object key (JSON
        # whitespace and ':' after the close), nothing is written. (b) the value stops right before the first omission marker at
        # or after `from` (SWEEP_MARKERS), and nothing is written when a marker starts it. (c) there is no stop at the
        # placeholder. The value end is then read with this bound as its limit (pair_value_end), which gives min(value end,
        # bound): the end the rule gave when it cut the whole value end back, without reading past the bound. A skipped value is
        # not read at all.
        #
        # Linear: the marker positions are found once and read with a forward pointer (value starts only grow); a close quote
        # (and whether its string is a key) found from one value start is reused for every later start up to it, so close scans
        # are disjoint; a written value's reads stay inside [start, bound] and the read goes on after it.
        sweep_marks = nil
        mark_at = 0
        close_from = close_at = -1
        close_key = false
        sweep_bound = lambda do |from|
          bound = length
          if document
            unless close_from >= 0 && from >= close_from && from <= close_at
              close = from
              close += t[close] == '\\' ? 2 : 1 while close < length && t[close] != '"'
              close_from = from
              close_at = [close, length].min
              close_key = false
              if close_at < length
                after = close_at + 1
                after += 1 while after < length && SWEEP_JSON_SPACES.key?(t[after])
                close_key = after < length && t[after] == ':'
              end
            end
            next -1 if close_key
            bound = close_at
          end
          unless sweep_marks
            sweep_marks = []
            if ascii
              text.scan(SWEEP_MARKERS) { sweep_marks << $~.byteoffset(0)[0] }
            else
              char_index = offset_maps(text)[1]
              text.scan(SWEEP_MARKERS) { sweep_marks << char_index[$~.byteoffset(0)[0]] }
            end
          end
          mark_at += 1 while mark_at < sweep_marks.length && sweep_marks[mark_at] < from
          if mark_at < sweep_marks.length
            next -1 if sweep_marks[mark_at] == from
            bound = sweep_marks[mark_at] if sweep_marks[mark_at] < bound
          end
          bound
        end

        # Only ':', '=', '%' and '-' start a branch; the read jumps from one to the next. In the sweep only a backslash does.
        triggers = []
        pattern = sweep ? SWEEP_TRIGGERS : PAIR_TRIGGERS
        if ascii
          text.scan(pattern) { triggers << $~.byteoffset(0)[0] }
        else
          to_char = offset_maps(text)[1]
          text.scan(pattern) { triggers << to_char[$~.byteoffset(0)[0]] }
        end
        trigger = 0
        while i < length
          trigger += 1 while trigger < triggers.length && triggers[trigger] < i
          break if trigger >= triggers.length
          i = triggers[trigger]
          # The sweep reads JSON-escaped separators only. A backslash run with none is passed whole, so each run is
          # read once. At an escaped separator the character is a backslash, so no base branch below can fire.
          sweep_width = sweep ? escaped_separator_width(t, i) : 0
          if sweep && sweep_width.zero?
            i += 1 while i < length && t[i] == '\\'
            next
          end
          char = t[i]
          start = stop = -1
          replacement = REDACTED
          userinfo = false
          quoted = char == ':' && i.positive? ? json_name(t, i) : nil
          if quoted
            quote = quoted[1]
            pair, name = quoted_pair.call(quoted)
            if pair
              value = i + 1
              value += 1 while value < length && JAVA_SPACE.key?(t[value])
              if !skip.empty? && (span_end = skipped.call(value)) >= 0
                i = [span_end, i + 1].max
                next
              end
              header = PAIR_LIST_HEADERS.key?(normalize(name))
              value_end = json_value_end(t, value, header, quote)
              value_end = consumed_end(t, value, value_end, decide) unless header
              start, stop, replacement = value, value_end, quote + REDACTED + quote if value_end > value
            end
            if start.negative?
              i += 1
              next
            end
          elsif char == ':' && t[i + 1] == '/' && t[i + 2] == '/' && i != dashes_colon
            limit = [length, i + 3 + 512].min
            stop_at = i + 3
            stop_at += 1 while stop_at < limit && !USERINFO_STOPS.key?(t[stop_at])
            # The '@' and ':' positions and the next space are looked up, not rescanned, so a text of many URLs stays linear.
            marks ||= {'@' => [], ':' => []}.tap { |found| t.each_with_index { |c, k| found[c] << k if found.key?(c) } }
            last_at = lambda do |from, to|
              k = (marks['@'].bsearch_index { |position| position >= to } || marks['@'].length) - 1
              k >= 0 && marks['@'][k] >= from ? marks['@'][k] : -1
            end
            at = last_at.call(i + 3, stop_at)
            if at < i + 3
              # A password may hold '/', '?' or '#': a user:password form before a later '@' in the same word runs to it.
              if space_next < i + 3
                space_next = [space_next + 1, i + 3].max
                space_next += 1 while space_next < length && !JAVA_SPACE.key?(t[space_next])
              end
              word = [space_next, i + 1024, length].min
              later = last_at.call(i + 3, word)
              colon = -1
              if later > i + 3
                k = marks[':'].bsearch_index { |position| position >= i + 3 }
                colon = marks[':'][k] if k && marks[':'][k] < later
              end
              at = later if later > i + 3 && colon > i + 3
            end
            if at < i + 3
              i += 3
              next
            end
            start, stop, userinfo = i + 3, at, true
          elsif (char == '=' || encoded_equals?(t, i)) && quoted_equals.call(i)
            size = char == '=' ? 1 : 3
            value = i + size
            value += 1 while value < length && value - i - size < 8 && t[value] == ' '
            if !skip.empty? && (span_end = skipped.call(value)) >= 0
              i = [span_end, i + 1].max
              next
            end
            name = quoted_pair.call(json_name(t, i))[1]
            start = value
            stop = equals_value_end.call(i, size, name)
            stop = consumed_end(t, value, stop, decide) unless PAIR_LIST_HEADERS.key?(normalize(name))
          elsif char == '=' || char == ':' || encoded_equals?(t, i)
            size = char == '=' || char == ':' ? 1 : 3
            pair, name, overflow = separator_pair(t, i, size, copied, credential)
            if pair
              value = i + size
              value += 1 while value < length && value - i - size < 8 && t[value] == ' '
              if !skip.empty? && (span_end = skipped.call(value)) >= 0
                # A span the catalog replaced: never read its value end (that read would run on over the rest of the URL).
                i = [span_end, i + 1].max
                next
              end
              start = value
              if !overflow && PAIR_LIST_HEADERS.key?(normalize(name))
                stop = value
                stop += 1 while stop < length && t[stop] != "\n" && t[stop] != "\r"
              else
                stop = consumed_end(t, value, pair_value_end(t, value), decide)
              end
            end
          elsif sweep_width.positive? && quoted_equals.call(i)
            # The sweep: an escaped '=' or ':' after a quoted name that is a credential or undecided pair, read as the
            # quoted '=' / %3D branch reads its separator, with the escaped separator's width.
            value = i + sweep_width
            value += 1 while value < length && value - i - sweep_width < 8 && t[value] == ' '
            # The sweep's end rule first (the document close quote and key skip, and never over an omission marker): a skipped
            # value is not read, and a written one is read up to the bound only.
            bound = sweep_bound.call(value)
            if bound.negative?
              i += sweep_width
              next
            end
            name = quoted_pair.call(json_name(t, i))[1]
            start = value
            stop = equals_value_end.call(i, sweep_width, name, bound)
            stop = consumed_end(t, value, stop, decide, bound) unless PAIR_LIST_HEADERS.key?(normalize(name))
          elsif sweep_width.positive?
            # The sweep: an escaped '=' or ':' read as the separator branch reads '=', ':' or %3D, with the escaped
            # separator's width; the name is read back from the start of the backslash run.
            pair, name, overflow = separator_pair(t, i, sweep_width, copied, credential)
            unless pair
              # No position inside the run or its five characters can write (a later backslash in the run has a backslash before
              # it, so it has neither a quoted name nor a name to read back): pass them whole.
              i += sweep_width
              next
            end
            value = i + sweep_width
            value += 1 while value < length && value - i - sweep_width < 8 && t[value] == ' '
            # The sweep's end rule first (see the branch above): the value end is read up to the bound only.
            bound = sweep_bound.call(value)
            if bound.negative?
              i += sweep_width
              next
            end
            start = value
            if !overflow && PAIR_LIST_HEADERS.key?(normalize(name))
              stop = value
              stop += 1 while stop < bound && t[stop] != "\n" && t[stop] != "\r"
              stop = bound if stop > bound
            else
              stop = consumed_end(t, value, pair_value_end(t, value, bound), decide, bound)
            end
          elsif char == '-' && flag_dashes(t, i).positive? && (i.zero? || space?(t[i - 1]) || encoded_space_width(t, i, 0).positive?)
            # A --name, or a single-dash flag with a full credential name (never -p or a cluster that is no credential name).
            dashes = flag_dashes(t, i)
            name_end = i + dashes
            name_end += 1 while name_end < length && PAIR_NAME_CHARS.key?(t[name_end]) && name_end - i < NAME_CAP + dashes
            overflow = name_end - i >= NAME_CAP + dashes && name_end < length && PAIR_NAME_CHARS.key?(t[name_end])
            name_end += 1 while overflow && name_end < length && PAIR_NAME_CHARS.key?(t[name_end])
            path_budget(sub(t, i, name_end)) if overflow
            if name_end < length && name_end - i - dashes >= (dashes == 2 ? 1 : 2) &&
               (dashes_space?(t[name_end]) || LINE_BREAKS.key?(t[name_end]) || encoded_space_ahead(t, name_end).positive?) &&
               (overflow || credential.call(sub(t, i, name_end)))
              value = name_end
              control = -1
              gap_end = name_end
              spaced = false
              while value < length
                if dashes_space?(t[value])
                  value += 1
                  spaced ||= control >= 0
                  next
                end
                width = encoded_space_ahead(t, value)
                break if width.zero?
                control = value if control.negative? && encoded_control?(t, value, width)
                value += width
                gap_end = value
              end
              if dashes_separator?(t, value)
                # A separator after the gap: the pair is name<gap>=value, read at the separator.
                dashes_colon = t[value] == ':' ? value : -1
                i = value
                next
              end
              from = control >= 0 ? control : value
              value_end = -1
              if value < length && LINE_BREAKS.key?(t[value])
                # After ONE line break the next line is read fresh; a blank line ends the --name.
                line = value + (t[value] == "\r" && t[value + 1] == "\n" ? 2 : 1)
                encoded = false
                while line < length
                  if dashes_space?(t[line])
                    line += 1
                    next
                  end
                  if encoded && LINE_BREAKS.key?(t[line])
                    line += t[line] == "\r" && t[line + 1] == "\n" ? 2 : 1
                    encoded = false
                    next
                  end
                  width = encoded_space_ahead(t, line)
                  break if width.zero?
                  control = line if control.negative? && encoded_control?(t, line, width)
                  line += width
                  encoded = true
                end
                if line >= length || LINE_BREAKS.key?(t[line]) || dashes_separator?(t, line)
                  if line >= length || LINE_BREAKS.key?(t[line])
                    i = name_end
                  else
                    dashes_colon = t[line] == ':' ? line : -1
                    i = line
                  end
                  next
                end
                if line_starts_pair?(t, line, credential)
                  if control >= 0
                    start, stop = control, gap_end
                  else
                    i = line
                    next
                  end
                else
                  from = control >= 0 ? control : line
                  value_end = word_end.call(from, line)
                end
              elsif control >= 0 && !spaced && value < length
                # An encoded control right before the word starts it.
                value_end = word_end.call(from, value)
              elsif value >= length || flag_ahead?(t, value, credential)
                start, stop = control, gap_end if control >= 0
              else
                value_end = word_end.call(from, value)
              end
              start, stop = from, value_end if value_end > from
            end
            if start.negative?
              i = name_end
              next
            end
          end
          if start >= 0 && !skip.empty?
            span_end = skipped.call(start)
            # User information that runs on past the catalog's own (to a later '@') is replaced whole, the span with it.
            if span_end >= 0 && !(userinfo && stop > span_end)
              i = [span_end, i + 1].max
              next
            end
          end
          if start >= copied && stop >= start
            if edit
              edit.call(start, stop, replacement)
            else
              out ||= +''
              out << sub(t, copied, start) << replacement
            end
            copied = stop
            i = [stop, i + 1].max
            next
          end
          i += 1
        end
        return text unless out
        out << sub(t, copied, length)
      end

      # A URL text built from kept and replaced pieces, recording by position every span the catalog replaced:
      # [start, stop, omission].
      class Rewrite
        attr_reader :spans, :edits
        def initialize
          @text = +''
          @spans = []
          @length = 0
          @src_pos = 0
          @edits = []
        end
        def keep(text)
          @text << text
          @length += text.length
          @src_pos += text.length
        end
        def put(text, omission = false, src_len = 0)
          @spans << [@length, @length + text.length, omission]
          @edits << [@src_pos, @src_pos + src_len, text]
          @text << text
          @length += text.length
          @src_pos += src_len
        end
        def unquote_plus_positions(raw)
          out = +''
          starts = []
          ends = []
          buf = +''.b
          b_starts = []
          b_ends = []
          flush = lambda do
            return if buf.empty?
            i = 0
            n = buf.bytesize
            while i < n
              b0 = buf.getbyte(i)
              size = 1
              if b0 < 0x80
                size = 1
              elsif b0 >= 0xC2 && b0 <= 0xDF && i + 1 < n && (buf.getbyte(i + 1) & 0xC0) == 0x80
                size = 2
              elsif b0 >= 0xE0 && b0 <= 0xEF && i + 2 < n && (buf.getbyte(i + 1) & 0xC0) == 0x80 && (buf.getbyte(i + 2) & 0xC0) == 0x80
                cp = ((b0 & 0x0F) << 12) | ((buf.getbyte(i + 1) & 0x3F) << 6) | (buf.getbyte(i + 2) & 0x3F)
                size = (cp >= 0x800 && (cp < 0xD800 || cp > 0xDFFF)) ? 3 : 1
              elsif b0 >= 0xF0 && b0 <= 0xF4 && i + 3 < n && (buf.getbyte(i + 1) & 0xC0) == 0x80 && (buf.getbyte(i + 2) & 0xC0) == 0x80 && (buf.getbyte(i + 3) & 0xC0) == 0x80
                cp = ((b0 & 0x07) << 18) | ((buf.getbyte(i + 1) & 0x3F) << 12) | ((buf.getbyte(i + 2) & 0x3F) << 6) | (buf.getbyte(i + 3) & 0x3F)
                size = (cp >= 0x10000 && cp <= 0x10FFFF) ? 4 : 1
              end
              chunk = buf.byteslice(i, size).force_encoding(Encoding::UTF_8)
              chunk = chunk.valid_encoding? ? chunk : "\uFFFD"
              rs = b_starts[i]
              re = b_ends[i + size - 1]
              chunk.each_char do |c|
                out << c
                starts << rs
                ends << re
              end
              i += size
            end
            buf.clear
            b_starts.clear
            b_ends.clear
          end
          i = 0
          n = raw.length
          while i < n
            c = raw[i]
            if c == '+'
              buf << 0x20
              b_starts << i
              b_ends << i + 1
              i += 1
            elsif c == '%' && i + 2 < n && raw[i + 1, 2].match?(/\A[0-9a-fA-F]{2}\z/)
              buf << raw[i + 1, 2].to_i(16)
              b_starts << i
              b_ends << i + 3
              i += 3
            else
              flush.call
              out << c
              starts << i
              ends << i + 1
              i += 1
            end
          end
          flush.call
          [out, starts, ends]
        end
        def region_decoded(raw_value)
          dec, raw_starts, raw_ends = unquote_plus_positions(raw_value)
          data = []
          Privacy.scan_text(DATA, dec, true).each do |start, stop|
            replacement = Privacy.data_uri(dec[start...stop])
            data << [start, stop, replacement] if replacement
          end
          base = @src_pos
          position = 0
          length = dec.length
          d = 0
          while position < length
            d += 1 while d < data.length && data[d][1] <= position
            if d < data.length && data[d][0] <= position
              stop = data[d][1]
              r_start = base + raw_starts[position]
              r_end = base + raw_ends[stop - 1]
              repl = data[d][2]
              @spans << [@length, @length + repl.length, true]
              @edits << [r_start, r_end, repl]
              @text << repl
              @length += repl.length
              position = stop
            else
              stop = d < data.length ? data[d][0] : length
              @text << dec[position...stop]
              @length += stop - position
              (position...stop).each do |j|
                rs = raw_starts[j]
                re = raw_ends[j]
                @edits << [base + rs, base + re, dec[j]] if raw_value[rs...re] != dec[j]
              end
              position = stop
            end
          end
          @src_pos = base + raw_value.length
        end
        # Each run [start, stop] (sorted, disjoint; an empty run inserts the placeholder) becomes the placeholder, and each
        # data URI in the original text its omission; where a run and a data URI overlap, the run's placeholder is written
        # and the data URI's omission covers the rest of it.
        def region(text, runs = [])
          data = []
          Privacy.scan_text(DATA, text, true).each do |start, stop|
            replacement = Privacy.data_uri(text[start...stop])
            data << [start, stop, replacement] if replacement
          end
          position = 0
          length = text.length
          r = d = 0
          last = nil
          loop do
            r += 1 while r < runs.length && runs[r][1] <= position && !(runs[r][0] == runs[r][1] && runs[r][1] == position)
            if r < runs.length && runs[r][0] == runs[r][1] && runs[r][1] == position
              put(REDACTED)
              last = [:run, r]
              r += 1
              next
            end
            d += 1 while d < data.length && data[d][1] <= position
            break if position >= length
            if r < runs.length && runs[r][0] <= position
              span_len = runs[r][1] - position
              if last != [:run, r]
                put(REDACTED, false, span_len)
                last = [:run, r]
              else
                @edits[-1][1] += span_len
                @src_pos += span_len
              end
              position = runs[r][1]
            elsif d < data.length && data[d][0] <= position
              stop = r < runs.length ? [data[d][1], runs[r][0]].min : data[d][1]
              span_len = stop - position
              if last != [:data, d]
                put(data[d][2], true, span_len)
                last = [:data, d]
              else
                @edits[-1][1] += span_len
                @src_pos += span_len
              end
              position = stop
            else
              stop = [length, (runs[r][0] if r < runs.length), (data[d][0] if d < data.length)].compact.min
              keep(text[position...stop])
              position = stop
              last = nil
            end
          end
        end
        def result = [@text, @spans]
      end

      # Replace each run [start, stop] (sorted, disjoint) with the placeholder. A span a run overlaps is dropped; the others move.
      def replace_runs(value, runs, spans)
        return [value, spans] if runs.empty?
        out = +''
        moved = []
        copied = shift = k = 0
        runs.each do |start, stop|
          while k < spans.length && spans[k][1] <= start
            moved << [spans[k][0] + shift, spans[k][1] + shift, spans[k][2]]
            k += 1
          end
          k += 1 while k < spans.length && spans[k][0] < stop
          out << value[copied...start] << REDACTED
          copied = stop
          shift += REDACTED.length - (stop - start)
        end
        spans[k..].each { |span| moved << [span[0] + shift, span[1] + shift, span[2]] }
        out << value[copied..]
        [out, moved]
      end

      # Whether a name after a '?' is a credential name: each name after a '?' of marks, up to stop, is read; a name longer
      # than NAME_CAP or one that holds more than QUESTION_CAP '?' marks is undecided (true).
      def after_question?(t, marks, stop)
        return false if marks.empty?
        return true if stop - marks[0] - 1 > NAME_CAP || marks.length > QUESTION_CAP
        marks.any? { |mark| query_name?(decode_component(sub(t, mark + 1, stop))) }
      end

      def question_name?(raw_name, decoded = decode_component(raw_name))
        return true if query_name?(decoded)
        t = raw_name.unpack('U*').map! { |code| [code].pack('U') }
        marks = []
        t.each_with_index do |char, at|
          next unless char == '?'
          break if marks.length > QUESTION_CAP
          marks << at
        end
        after_question?(t, marks, t.length)
      end

      # Where a credential-named pair after a second '?' starts in a query or fragment value (after its '='), or -1.
      def second_question_cut(raw_value)
        return -1 unless raw_value.include?('?')
        t = raw_value.unpack('U*').map! { |code| [code].pack('U') }
        i = t.index('?')
        marks = []
        while i < t.length
          if t[i] == '?'
            marks << i if marks.length <= QUESTION_CAP
          elsif t[i] == '='
            return i + 1 if !marks.empty? && after_question?(t, marks, i)
            marks = []
          end
          i += 1
        end
        -1
      end

      # The URL path pair rule: every '=' and %3D in each path segment; a credential name's value is replaced to the next
      # pair in the segment or the segment end.
      def path_pairs(base, out)
        b = base.unpack('U*').map! { |code| [code].pack('U') }
        path = 0
        lowered = base[0, 8].downcase
        if lowered.start_with?('http://') || lowered.start_with?('https://')
          path = find(b, '/', base.index('//') + 2)
          path = b.length if path.negative?
        end
        runs = []
        position = path
        while position < b.length
          stop = find(b, '/', position + 1)
          stop = b.length if stop.negative?
          first = b[position] == '/' ? position + 1 : position
          k = name = first
          decided = false
          while k < stop
            char = b[k]
            if PATH_PAIR_SEPARATORS.key?(char)
              k += 1
              name = k
              next
            end
            size = char == '=' ? 1 : (encoded_equals?(b, k) ? 3 : 0)
            if size.zero?
              k += 1
              next
            end
            credential = k > name && credential_name?(decode_percent(sub(b, name, k)))
            credential = credential_name?(decode_percent(sub(b, first, k))) if !decided && !credential && k > first
            decided = true
            if credential
              value_end = path_value_end(b, k + size, stop)
              runs << [k + size, value_end]
              k = name = value_end
            else
              k = name = k + size
            end
          end
          position = stop
        end
        out.region(base, runs)
      end

      def path_value_end(b, start, stop)
        k = start
        while k < stop
          unless PATH_PAIR_SEPARATORS.key?(b[k])
            k += 1
            next
          end
          j = k + 1
          j += 1 while j < stop && !PATH_PAIR_SEPARATORS.key?(b[j]) && b[j] != '=' && !encoded_equals?(b, j)
          return k if j < stop && j > k + 1 && !PATH_PAIR_SEPARATORS.key?(b[j])
          k = j
        end
        stop
      end

      # The part of a URL after its '#': split at '&' like a query; a credential-named pair's value (the name read whole or
      # after a '?') is replaced to the next '&', and so is a credential pair after a second '?' in any other value.
      def tail_pairs(segment, out)
        runs = []
        offset = 0
        segment.split('&', -1).each do |piece|
          raw_name, equals, raw_value = piece.partition('=')
          value = offset + raw_name.length + equals.length
          stop = offset + piece.length
          if !equals.empty? && question_name?(raw_name)
            runs << [value, stop]
          elsif !equals.empty?
            cut = second_question_cut(raw_value)
            runs << [value + cut, stop] if cut >= 0
          end
          offset = stop + 1
        end
        out.region(segment, runs)
      end

      # Queries are flat objects: index hints before scrubbing any value, keeping duplicates.
      def query_hints(parsed, budget)
        index_hints(parsed.filter_map { |_, equals, _, name, decoded| [name, decoded] unless equals.empty? }, '', {}, budget)
      end

      # Replacement and character offset in the *un-percent-decoded* value. Both
      # rendering a framed URL and editing its escaped spelling use this decision.
      def query_value_edit(raw_name, raw_value, name, decoded, hints)
        return [0, REDACTED] if question_name?(raw_name, name)
        replacement = media_replacement(decoded, name, false, false, hints)
        return [0, replacement] if replacement
        cut = second_question_cut(raw_value)
        [cut, REDACTED] if cut >= 0
      end

      # Scrub one already-framed URL: [text, spans the catalog replaced].
      def framed_url_with_edits(original, budget)
        out = Rewrite.new
        base, question, parsed, hashmark, fragment = query_parts(original)
        if (userinfo = USERINFO.match(base))
          out.keep(userinfo[1])
          out.put(REDACTED, false, userinfo.end(0) - 1 - userinfo[1].length)
          out.keep('@')
          base = userinfo.post_match
        end
        path_pairs(base, out)
        out.keep(question)
        hints = query_hints(parsed, budget)
        parsed.each_with_index do |(raw_name, equals, raw_value, name, decoded), index|
          out.keep('&') if index.positive?
          out.keep(raw_name + equals)
          next if equals.empty?
          if (edit = query_value_edit(raw_name, raw_value, name, decoded, hints))
            cut, replacement = edit
            out.keep(raw_value[0...cut]) if cut.positive?
            out.put(replacement, replacement != REDACTED, raw_value.length - cut)
          elsif (data_uri(decoded) || data_text(decoded)) != decoded
            out.region_decoded(raw_value)
          else
            out.keep(raw_value)
          end
        end
        out.keep(hashmark)
        tail_pairs(fragment, out) unless hashmark.empty?
        text, spans = out.result
        [text, spans, out.edits]
      end

      def framed_url(original, budget)
        text, spans, = framed_url_with_edits(original, budget)
        [text, spans]
      end

      def url_value(original, budget) = framed_url(original, budget)[0]

      # Only userinfo and sensitive query values own source in an escaped URL.
      # Offsets are characters of the token, not offsets in a re-rendered URL.
      def escaped_url_edits(token, budget)
        base, question, parsed, = query_parts(token)
        if (userinfo = USERINFO.match(base))
          yield userinfo.end(1), userinfo.end(0) - 1, REDACTED
        end
        return if question.empty?
        hints = query_hints(parsed, budget)
        offset = base.length + 1
        parsed.each do |raw_name, equals, raw_value, name, decoded|
          path_budget(name) if equals.empty? # pairs with '=' were checked by index_hints
          first = offset + raw_name.length + equals.length
          last = first + raw_value.length
          offset = last + 1
          next unless first < last
          edit = query_value_edit(raw_name, raw_value, name, decoded, hints)
          yield first + edit[0], last, edit[1] if edit && first + edit[0] < last
        end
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
        marker = 0
        scan_text(TEXT, view.text, false).each do |first, last, kind, byte, stop|
          next unless kind == :url && owners[last] - owners[first] > last - first
          token = view.text.byteslice(byte, stop - byte)
          token = token.delete_suffix("'") if byte.positive? && view.text.getbyte(byte - 1) == 39
          escaped_url_edits(token, work[2]) do |start, finish, replacement|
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

      # On a document leaf/key pass final: false; the document (not its leaves)
      # gets the existing document sweep after serialization. For a final scalar
      # or map key both edit producers read the same base and it is written once.
      # The caller owns the snapshot and catches exhaustion at the value root.
      class EscapedBudget < PathBudget; end
      def export_text(text, secrets, budget, final: true)
        raise EscapedBudget if budget.work_spent?
        return text unless text.include?('\\')
        budget.spend(text.bytesize)
        chars = text.chars
        plain = normalized_secrets(secrets).plain
        view = escaped_view(text, chars)
        edits = SourceEdits.new
        work = [0, 0, budget]
        escaped_spelling_edits(view, plain, work, edits)
        check_fragments = !edits.empty? && !plain.empty?
        pair_pass(text, [], true) { |first, last, replacement| edits.add(first, last, replacement) } if final
        if check_fragments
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

      # The runs [start, stop] (character indices) of a value shape's matches.
      def shape_runs(shape, text)
        runs = shape_byte_runs(shape, text)
        return runs if runs.empty? || text.ascii_only?
        to_char = offset_maps(text)[1]
        runs.map { |start, stop| [to_char[start], to_char[stop]] }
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

      # ---- Joined edits and the overlap union (spec README: "Joined edits", "Overlap union", "Fail closed on a rewritten URL
      # token"; Reference.joined_edits, overlap_runs, catalog_edits, close_overlaps) ----
      # Positions are character indices. An edit is [start, stop, replacement] on the text one step reads; one step's edits are
      # sorted and disjoint, and writing them (apply_edits) gives exactly that step's result. clean_string records the edits of
      # every step only for a text that holds a run of registered-secret occurrences; any other text takes the steps as before.
      UNION_MARKER = Regexp.new('\\A(?:' + SPELLING_MARKERS.source + ')\\z')

      # Write sorted, disjoint edits once; every other character keeps its original spelling.
      def apply_edits(text, edits, chars = nil)
        return text if edits.empty?
        chars ||= text.chars
        out = +''
        copied = 0
        edits.each do |start, stop, replacement|
          out << sub(chars, copied, start) << replacement
          copied = stop
        end
        out << sub(chars, copied, chars.length)
      end

      # Coalesce edits read in order of start: edits that overlap become one over their union, written as the placeholder
      # unless both write the same text. Touching edits stay apart.
      def merge_edits(edits)
        merged = []
        edits.each do |start, stop, replacement|
          if !merged.empty? && start < merged[-1][1]
            first, last, written = merged[-1]
            merged[-1] = [first, [last, stop].max, written == replacement ? written : REDACTED]
          else
            merged << [start, stop, replacement]
          end
        end
        merged
      end

      # The text budget charge of the joined edits and of the overlap union; exhaustion makes the whole exported value the
      # placeholder, as for the escaped spellings.
      def charge_text(budget, amount)
        budget.spend(amount)
      rescue Limit
        raise EscapedBudget
      end

      # The character spans [start, stop] of the hits of secret in a text, left to right; overlapping hits too when overlap is
      # true. bytes is the text's binary copy (made once per text), to_char its byte-to-character map (nil when ASCII only).
      def char_hits(bytes, secret, overlap, to_char)
        hits = []
        needle = secret.b
        from = 0
        while (at = bytes.index(needle, from))
          stop = at + needle.bytesize
          hits << (to_char ? [to_char[at], to_char[stop]] : [at, stop])
          from = at + (overlap ? 1 : needle.bytesize)
        end
        hits
      end

      # The source spans [start, stop] of every registered secret matched on an escaped view (escaped_view), at every position,
      # whose source holds at least one escape. A match that holds a boundary is none.
      def escaped_occurrences(view, plain)
        found = []
        owners = view.source_at
        bytes = view.text.b
        to_char = view.text.ascii_only? ? nil : offset_maps(view.text)[1]
        plain.each do |secret|
          boundary = 0
          char_hits(bytes, secret, true, to_char).each do |first, last|
            boundary += 1 while boundary < view.boundaries.length && view.boundaries[boundary][1] <= first
            next if boundary < view.boundaries.length && view.boundaries[boundary][0] < last
            found << [owners[first], owners[last]] if owners[last] - owners[first] > last - first
          end
        end
        found
      end

      # The runs [start, stop] the raw secret pass replaces, by position: the secrets in the pass's order, each found left to
      # right without overlap where the text holds no placeholder and no run of an earlier secret. Writing the placeholder over
      # these runs gives the raw pass's result on the same text.
      def raw_secret_runs(text, plain)
        bytes = text.b
        to_char = text.ascii_only? ? nil : offset_maps(text)[1]
        taken = char_hits(bytes, REDACTED, false, to_char)
        runs = []
        plain.each do |secret|
          found = []
          cursor = 0
          char_hits(bytes, secret, true, to_char).each do |first, last|
            next if first < cursor
            k = (taken.bsearch_index { |start, _| start >= last } || taken.length) - 1
            next if k >= 0 && taken[k][1] > first
            found << [first, last]
            cursor = last
          end
          next if found.empty?
          runs.concat(found)
          taken = (taken + found).sort
        end
        runs.sort
      end

      # Every registered-secret occurrence of text grouped into maximal runs of overlapping occurrences, sorted:
      # [start, stop, raw, count]. Raw occurrences are found at every position (self-overlapping ones included); one that holds a
      # character of a placeholder already in the text is none. With view (the escaped view of the same text) the escaped
      # occurrences are added by their source spans. raw: the run holds a raw occurrence; count: its occurrences. Runs that only
      # touch stay apart.
      def overlap_occurrences(text, plain, view)
        bytes = text.b
        to_char = text.ascii_only? ? nil : offset_maps(text)[1]
        held = char_hits(bytes, REDACTED, false, to_char).map(&:first)
        size = REDACTED.length
        spans = []
        plain.each do |secret|
          char_hits(bytes, secret, true, to_char).each do |first, last|
            k = held.bsearch_index { |at| at >= first - size + 1 }
            spans << [first, last, 1] if k.nil? || held[k] >= last
          end
        end
        escaped_occurrences(view, plain).each { |first, last| spans << [first, last, 0] } if view
        runs = []
        spans.sort.each do |first, last, raw|
          if !runs.empty? && first < runs[-1][1]
            run = runs[-1]
            run[1] = last if last > run[1]
            run[2] ||= raw == 1
            run[3] += 1
          else
            runs << [first, last, raw == 1, 1]
          end
        end
        runs
      end

      # The runs the overlap union closes: those that hold a raw occurrence (a run of escaped occurrences alone is left to the
      # escaped spellings, as before). The read is charged to the text budget (the text's bytes, as the escaped read is)
      # once, exactly when one of these runs holds two or more occurrences.
      def overlap_runs(text, plain, budget, view)
        return [] if plain.empty?
        runs = overlap_occurrences(text, plain, view).select { |run| run[2] }
        charge_text(budget, text.bytesize) if runs.any? { |run| run[3] >= 2 }
        runs
      end

      # The joined edits of a text before its raw steps (not a whole URL value, not a JSON document): an escaped spelling of a
      # registered secret that a raw replacement overlaps is replaced whole, together with that replacement, as one placeholder.
      # Three sets are read on this same text: the escaped occurrences (overlapping ones coalesced), the runs the raw secret pass
      # replaces, and the URL catalog's userinfo and sensitive query value edits of each URL token an escaped occurrence
      # overlaps (an enclosing closing quote outside the token, an edit cut before an omission marker). They merge by position
      # (overlap joins, touching stays apart); each merged group that holds an escaped occurrence and one of the others is
      # returned as one placeholder edit, and nothing else.
      def joined_edits(text, chars, view, plain)
        escaped = []
        escaped_occurrences(view, plain).sort.each do |first, last|
          if !escaped.empty? && first < escaped[-1][1]
            escaped[-1][1] = last if last > escaped[-1][1]
          else
            escaped << [first, last]
          end
        end
        return [] if escaped.empty?
        raw = raw_secret_runs(text, plain)
        scan_text(TEXT, text, false).each do |start, stop, kind|
          next unless kind == :url && escaped.any? { |first, last| first < stop && start < last }
          stop -= 1 if start.positive? && chars[start - 1] == "'" && chars[stop - 1] == "'"
          escaped_url_edits(sub(chars, start, stop), Budget.new) do |first, last, _replacement|
            next unless first < last
            left = start + first
            right = start + last
            marker = view.omissions.find { |at| left <= at && at < right }
            right = marker if marker
            raw << [left, right] if right > left
          end
        end
        merged = []
        (escaped.map { |first, last| [first, last, 1] } + raw.map { |first, last| [first, last, 0] }).sort.each do |first, last, flag|
          if !merged.empty? && first < merged[-1][1]
            group = merged[-1]
            group[1] = last if last > group[1]
            group[2] ||= flag == 1
            group[3] ||= flag.zero?
          else
            merged << [first, last, flag == 1, flag.zero?]
          end
        end
        merged.filter_map { |first, last, has_escaped, has_raw| [first, last, REDACTED] if has_escaped && has_raw }
      end

      # The URL and data URI catalog's rewrites of text as edits on it: [edits, opaque]. written holds each rewritten token
      # [start, original, kind, replacement] in order. A URL token whose userinfo and sensitive query value edits
      # (escaped_url_edits) write exactly the catalog's replacement gives those edits; a token replaced whole with the
      # placeholder or an omission marker gives one edit over the token. Any other rewrite (a URL path or fragment pair, a data
      # URI inside a query value, anything else not known by position) is one edit over the whole token, listed in opaque too.
      # An enclosing closing single quote stays outside a URL token.
      def catalog_edits(text, written)
        chars = text.chars
        edits = []
        opaque = []
        written.each do |start, original, kind, replacement|
          closing = kind == :url && start.positive? && chars[start - 1] == "'" && original.end_with?("'") ? 1 : 0
          stop = start + original.length - closing
          replacement = replacement[0, replacement.length - closing]
          if kind == :url
            core = original[0, original.length - closing]
            rewritten, _, fine = framed_url_with_edits(core, Budget.new)
            if rewritten == replacement && apply_edits(core, fine) == replacement
              fine.each { |first, last, piece| edits << [start + first, start + last, piece] }
              next
            end
          end
          edits << [start, stop, replacement]
          opaque << [start, stop] unless UNION_MARKER.match?(replacement)
        end
        [edits, opaque]
      end

      # The image of each span [start, stop] of a text in the text that sorted, disjoint edits write from it: the smallest span
      # that holds every character the span's characters became. A span end inside an edit moves to that edit's written start
      # (a start) or written end (an end); any other position moves by the length change of the edits before it. An edit that
      # writes without reading (start == stop) is inside an image only when the span holds the characters on both sides of it.
      def map_spans(spans, edits)
        return spans if edits.empty?
        starts = edits.map(&:first)
        shifts = [0]
        edits.each { |start, stop, replacement| shifts << shifts[-1] + replacement.length - (stop - start) }
        image = lambda do |position, is_end|
          character = is_end ? position - 1 : position
          k = (starts.bsearch_index { |at| at > character } || starts.length) - 1
          if k >= 0 && character < edits[k][1]
            edits[k][0] + shifts[k] + (is_end ? edits[k][2].length : 0)
          else
            character + shifts[k + 1] + (is_end ? 1 : 0)
          end
        end
        spans.map { |start, stop| [image.call(start, false), image.call(stop, true)] }
      end

      # The overlap union, after every step: each run of overlapping registered-secret occurrences (overlap_runs, on the text
      # clean_string received) becomes ONE placeholder in value. steps holds each step's [edits, opaque] in order; each run is
      # carried through every step by position, so its image holds exactly what its characters became. A run is not written
      # when one edit of some step held the whole run (it is inside that edit's placeholder, omission marker or quoted
      # placeholder), except that a run meeting an opaque catalog edit never counts as held there: its image then widens to the
      # whole written token, which becomes one placeholder with the rest of the run. Images that overlap are written as one
      # placeholder; images that touch stay apart. Nothing outside the images changes.
      def pair_name_end(text, val_start, escaped)
        chars = text.chars
        pos = val_start
        if escaped
          pos -= 1 while pos > 0 && val_start - pos < 8 && chars[pos - 1] == ' '
          if pos >= 6 && chars[pos - 6] == '\\' &&
             %w[u003d u003D u003a u003A].include?(chars[(pos - 5)...pos].join)
            pos -= 5
            pos -= 1 while pos > 0 && chars[pos - 1] == '\\'
            return gap_start(chars, pos, 0)
          end
          return pos
        end
        while pos > 0
          if space?(chars[pos - 1])
            pos -= 1
            next
          end
          w = encoded_space_width(chars, pos, 0)
          break if w.zero?

          pos -= w
        end
        return gap_start(chars, pos - 1, 0) if pos > 0 && (chars[pos - 1] == '=' || chars[pos - 1] == ':')
        if pos >= 3 && chars[pos - 3] == '%' && chars[pos - 2] == '3' && (chars[pos - 1] == 'D' || chars[pos - 1] == 'd')
          return gap_start(chars, pos - 3, 0)
        end

        pos
      end

      def separator_touched_pairs(text, pair_edits, secret_spans, escaped)
        return [] if pair_edits.empty? || secret_spans.empty?

        kept = []
        j = 0
        count = secret_spans.length
        pair_edits.each do |start, stop, piece|
          next if start >= stop

          name_end = pair_name_end(text, start, escaped)
          j += 1 while j < count && secret_spans[j][1] < name_end
          kept << [start, stop, piece] if j < count && secret_spans[j][0] < stop
        end
        kept
      end

      def close_overlaps(value, runs, steps)
        close_overlaps_edits(value, runs, steps)[0]
      end

      def close_overlaps_edits(value, runs, steps)
        return [value, []] if runs.empty?

        spans = runs.map { |run| [run[0], run[1]] }
        keep = Array.new(spans.length, false)
        steps.each do |edits, opaque|
          starts = edits.map(&:first)
          spans.each_with_index do |(start, stop), index|
            next if keep[index] || opaque.any? { |first, last| first < stop && start < last }
            k = (starts.bsearch_index { |at| at > start } || starts.length) - 1
            if k >= 0 && edits[k][0] <= start && stop <= edits[k][1]
              piece = edits[k][2]
              if UNION_MARKER.match?(piece) || (piece.length >= 2 && (piece[0] == '"' || piece[0] == "'") && piece[0] == piece[-1] && UNION_MARKER.match?(piece[1...-1]))
                keep[index] = true
              end
            end
          end
          spans = map_spans(spans, edits)
        end
        writes = []
        spans.each_with_index do |(start, stop), index|
          next if keep[index] || start >= stop
          if !writes.empty? && start < writes[-1][1]
            writes[-1][1] = stop if stop > writes[-1][1]
          else
            writes << [start, stop]
          end
        end
        return [value, []] if writes.empty?
        chars = value.chars
        applied = writes.filter_map { |start, stop| [start, stop, REDACTED] unless sub(chars, start, stop) == REDACTED }
        [apply_edits(value, applied, chars), applied]
      end

      def close_pair_edits(value, pair_edits, steps, covered = nil)
        return [value, []] if pair_edits.empty?

        spans = pair_edits.map { |start, stop, _| [start, stop] }
        reps = pair_edits.map { |_, _, piece| piece }
        keep = Array.new(spans.length, false)
        touched = Array.new(spans.length, false)
        steps.each do |edits, opaque|
          next if edits.empty?

          starts = edits.map(&:first)
          spans.each_with_index do |(start, stop), index|
            next if keep[index]
            if opaque.any? { |first, last| first < stop && start < last }
              touched[index] = true
              next
            end
            k = (starts.bsearch_index { |at| at > start } || starts.length) - 1
            if k >= 0 && edits[k][0] <= start && stop <= edits[k][1]
              keep[index] = true
              next
            end
            if (k >= 0 && edits[k][1] > start) || (k + 1 < edits.length && edits[k + 1][0] < stop)
              touched[index] = true
            end
          end
          spans = map_spans(spans, edits)
        end
        if covered && !covered.empty?
          cov_starts = covered.map(&:first)
          spans.each_with_index do |(start, stop), index|
            next if keep[index]

            k = (cov_starts.bsearch_index { |at| at > start } || cov_starts.length) - 1
            keep[index] = true if k >= 0 && covered[k][0] <= start && stop <= covered[k][1]
          end
        end
        writes = []
        spans.each_with_index do |(start, stop), index|
          next if keep[index] || start >= stop

          written = touched[index] ? REDACTED : reps[index]
          if !writes.empty? && start < writes[-1][1]
            writes[-1][1] = stop if stop > writes[-1][1]
            writes[-1][2] = REDACTED
          else
            writes << [start, stop, written]
          end
        end
        return [value, []] if writes.empty?

        chars = value.chars
        applied = writes.filter_map { |start, stop, written| [start, stop, written] unless sub(chars, start, stop) == written }
        [apply_edits(value, applied, chars), applied]
      end

      # Every exported string: the URL catalog and data URIs, then known secrets, then value shapes, then the pair rule.
      # structured: the text is the re-dumped JSON of a structured string, whose leaf strings already went through the pair
      # rule one by one; it is not read again. A whole URL value at a framed site keeps, by position, the spans the catalog
      # replaced; the pair rule skips only those. The result is BASE's; Privacy.emit sweeps each final exported string after the export (sweep).
      def clean_string(value, secrets, budget = Budget.new, framed = true, structured = false)
        budget.spend(value.bytesize)
        # The span has used all the matching work it may: nothing more of it is read.
        return REDACTED if budget.work_spent?
        text = value.encode('UTF-8', invalid: :replace, undef: :replace)
        replacement = media_replacement(text, '', false, false, {}, framed)
        return replacement if replacement
        # Secrets one at a time, longest first (the caller's order), none matching across a placeholder. After the pair rule
        # the overlap union (close_overlaps) writes each run of overlapping registered-secret occurrences of the text as one
        # placeholder, by position; then whatever of a secret is left beside a placeholder that was already in the text is
        # closed (see close_fragments).
        # Secrets are read as the registry reads them (invalid bytes become U+FFFD), never skipped for their bytes.
        plain = if secrets.instance_of?(NormalizedSecrets)
                  secrets.plain
                else
                  normalize_secrets(secrets).select { |secret| secret != REDACTED && !secret.include?(REDACTED) }
                end
        if framed && url_value?(text)
          # A whole URL value: no joined edits and no escaped occurrences. The catalog's rewrite of the value is one token at 0.
          source = text
          runs = overlap_runs(source, plain, budget, nil)
          text, spans = framed_url(text, budget)
          steps = runs.empty? ? [] : [catalog_edits(source, text == source ? [] : [[0, source, :url, text]])]
          raw_spans = plain.empty? ? [] : raw_secret_runs(text, plain)
          pre_pairs = []
          unless raw_spans.empty?
            pp = []
            pair_pass(text, spans, false) { |first, last, piece| pp << [first, last, piece] }
            pre_pairs = separator_touched_pairs(text, pp, raw_spans, false)
          end
          track = !runs.empty? || !pre_pairs.empty?
          pair_step_start = steps.length
          plain.each do |secret|
            found = []
            offset = 0
            text.split(REDACTED, -1).each do |part|
              to_char = nil
              exact_hits(part, secret) do |first, last|
                unless part.ascii_only?
                  to_char ||= offset_maps(part)[1]
                  first = to_char[first]; last = to_char[last]
                end
                found << [offset + first, offset + last]
              end
              offset += part.length + REDACTED.length
            end
            text, spans = replace_runs(text, found, spans)
            steps << [found.map { |first, last| [first, last, REDACTED] }, []] if track
          end
          VALUE_SHAPES.each do |shape|
            found = shape_runs(shape, text)
            text, spans = replace_runs(text, found, spans)
            steps << [found.map { |first, last| [first, last, REDACTED] }, []] if track
          end
          # The pair rule reads the text the secrets left, one secret at a time; the overlap union is written after it.
          if track
            edits = []
            pair_pass(text, spans, false) { |first, last, piece| edits << [first, last, piece] }
            steps << [edits, []]
            text, close_writes = close_overlaps_edits(apply_edits(text, edits), runs, steps)
            steps << [close_writes, []] unless close_writes.empty?
            text, = close_pair_edits(text, pre_pairs, steps[pair_step_start..]) unless pre_pairs.empty?
          else
            text = pair_rule(text, spans)
          end
          return close_fragments(text, plain, [0, 0, budget])
        end
        source = text
        view = nil
        joined = []
        if !structured && !plain.empty? && text.include?('\\')
          # Joined edits, read on the original text before the raw steps; charged before the escaped view is built.
          charge_text(budget, text.bytesize)
          chars = text.chars
          view = escaped_view(text, chars)
          joined = joined_edits(text, chars, view, plain)
          text = apply_edits(text, joined, chars)
        end
        # The runs of the text as received (the escaped occurrences on the view the joined edits read). Each step below
        # records its edits only when there is a run to close.
        runs = overlap_runs(source, plain, budget, view)
        joined_pairs = []
        if !structured && !joined.empty?
          url_spans = []
          substitute(TEXT, source, false) do |original, _, start, _|
            url_spans << [start, start + original.length, false]
            original
          end
          jp = []
          pair_pass(source, url_spans, false) { |first, last, piece| jp << [first, last, piece] }
          joined_pairs = separator_touched_pairs(source, jp, joined.map { |s, e, _| [s, e] }, false)
        end
        record_all = !runs.empty? || !joined_pairs.empty?
        steps = record_all ? [[joined, []]] : []
        written = record_all ? [] : nil
        original_text = text
        text = substitute(TEXT, text, false) do |original, kind, start, byte_start|
          replaced = if kind == :data
                       data_text(original)
                     else
                       # Retain enclosing single quotes in prose without treating internal apostrophes as delimiters.
                       token = original
                       closing_quote = ''
                       if byte_start.positive? && original_text.byteslice(byte_start - 1, 1) == "'" && token.end_with?("'")
                         token = token[0...-1]
                         closing_quote = "'"
                       end
                       url_value(token, budget) + closing_quote
                     end
          written << [start, original, kind, replaced] if written && replaced != original
          replaced
        end
        steps << catalog_edits(original_text, written) if record_all
        raw_spans = plain.empty? ? [] : raw_secret_runs(text, plain)
        pre_pairs = []
        pre_sweep = []
        if !structured && !raw_spans.empty?
          pp = []
          pair_pass(text, [], false) { |first, last, piece| pp << [first, last, piece] }
          pre_pairs = separator_touched_pairs(text, pp, raw_spans, false)
          if text.include?('\\')
            ps = []
            pair_pass(text, [], true) { |first, last, piece| ps << [first, last, piece] }
            pre_sweep = separator_touched_pairs(text, ps, raw_spans, true)
          end
        end
        track = record_all || !pre_pairs.empty? || !pre_sweep.empty?
        pair_step_start = steps.length
        if track
          edits = raw_spans.map { |first, last| [first, last, REDACTED] }
          text = apply_edits(text, edits)
          steps << [edits, []]
        else
          plain.each do |secret|
            text = text.split(REDACTED, -1).map { |part| part.gsub(secret, REDACTED) }.join(REDACTED)
          end
        end
        VALUE_SHAPES.each do |shape|
          if track
            edits = shape_runs(shape, text).map { |first, last| [first, last, REDACTED] }
            text = apply_edits(text, edits)
            steps << [edits, []]
          else
            text = shape_gsub(shape, text)
          end
        end
        unless structured
          if track
            edits = []
            pair_pass(text, [], false) { |first, last, piece| edits << [first, last, piece] }
            text = apply_edits(text, edits)
            steps << [edits, []]
          else
            text = pair_rule(text)
          end
        end
        if track
          text, close_writes = close_overlaps_edits(text, runs, steps)
          steps << [close_writes, []] unless close_writes.empty?
          if !structured && !joined_pairs.empty?
            text, jp_writes = close_pair_edits(text, joined_pairs, steps)
            steps << [jp_writes, []] unless jp_writes.empty?
          end
          if !structured && !pre_pairs.empty?
            text, pp_writes = close_pair_edits(text, pre_pairs, steps[pair_step_start..])
            steps << [pp_writes, []] unless pp_writes.empty?
          end
          if !structured && !pre_sweep.empty?
            post_sweep = []
            pair_pass(text, [], true) { |first, last, piece| post_sweep << [first, last, piece] }
            text, = close_pair_edits(text, pre_sweep, steps[pair_step_start..], post_sweep)
          end
        end
        close_fragments(text, plain, [0, 0, budget])
      end
    end
  end
end
