# frozen_string_literal: true
require_relative 'config'
require_relative 'privacy_catalog'
module TraceAI
  module Auto
    # Which names and values are credentials. The rule is the same in every SDK: its word lists are credential-rule.json and
    # its examples credential-rule-fixtures.jsonl, both in spec/auto-instrumentation. A name that holds a pattern of the
    # privacy catalog always hides its value in structured data (published?); in text, and for the words that the patterns do
    # not hold (pass, pin, pwd, ...), the value decides too.
    #
    # Everything here reads narrow text (see narrow): a binary string with one byte per character, so that every position is
    # a character position and every character class is written out in ASCII.
    module CredentialRule
      WORDS = Codec.parse(File.binread(File.join(__dir__, 'credential-rule.json'))).freeze
      REDACTED = Privacy::REDACTED.b.freeze

      # ---- Narrow text ----
      # A byte above 0x7F stands for one character (those below) or for a class of characters no part of the rule tells apart.
      WIDE_BLANK = 0x80 # a blank that a typographic text uses for a space
      OTHER_BLANK = 0x81 # NEL and the line and paragraph separators
      BYTE_ORDER_MARK = 0x82
      ZERO_WIDTH = 0x83
      GUILLEMET = 0x84
      DOUBLE_QUOTE = 0x85
      SINGLE_QUOTE = 0x86
      WIDE_EQUALS = 0x87
      WIDE_COLON = 0x88
      LOW_OTHER = 0x89 # below U+00C0
      LETTER_OTHER = 0x8A # U+00C0 to U+04FF: Latin and Cyrillic
      HIGH_OTHER = 0x8B # another script
      FIRST_MARK = 0x8C
      FIRST_LETTER = 0xA0
      FIRST_HIGH = 0xD0
      FOREIGN_WORDS = ['passwort', 'kennwort', 'mot de passe', "contrase\u00f1a", 'contrasena', 'senha', 'wachtwoord', "has\u0142o", 'heslo',
                       "\u043f\u0430\u0440\u043e\u043b\u044c", "\u5bc6\u7801", "\u30d1\u30b9\u30ef\u30fc\u30c9"].freeze
      NARROW = begin
        codes = {}
        [0xA0, 0x1680, *0x2000..0x200A, 0x202F, 0x205F, 0x3000].each { |code| codes[code] = WIDE_BLANK }
        [0x85, 0x2028, 0x2029].each { |code| codes[code] = OTHER_BLANK }
        codes[0xFEFF] = BYTE_ORDER_MARK
        [0x200B, 0x200C, 0x200D, 0x2060].each { |code| codes[code] = ZERO_WIDTH }
        [0xAB, 0xBB].each { |code| codes[code] = GUILLEMET }
        [0x201C, 0x201D, 0x201E].each { |code| codes[code] = DOUBLE_QUOTE }
        [0x2018, 0x2019, 0x201A].each { |code| codes[code] = SINGLE_QUOTE }
        codes[0xFF1D] = WIDE_EQUALS
        codes[0xFF1A] = WIDE_COLON
        # Marks of a sentence and of a mask: an ellipsis, a bullet, the full stop and question marks of other scripts.
        [0xBF, 0xA1, 0x2026, 0x2022, 0x3002, 0xFF1F].each_with_index { |code, index| codes[code] = FIRST_MARK + index }
        letter = FIRST_LETTER
        high = FIRST_HIGH
        (WORDS.values.flatten + FOREIGN_WORDS).flat_map { |word| [word, word.upcase, word.downcase] }.join.each_char.map(&:ord).uniq.sort.each do |code|
          next if code < 0x80 || codes.key?(code)
          if code.between?(0xC0, 0x4FF)
            raise 'the word lists hold too many different letters' if letter >= FIRST_HIGH
            codes[code] = letter
            letter += 1
          else
            raise 'the word lists hold too many different characters' if high > 0xFF
            codes[code] = high
            high += 1
          end
        end
        codes.freeze
      end
      def self.narrow(text)
        return text.b if text.ascii_only?
        text.unpack('U*').map! { |code| code < 0x80 ? code : narrow_code(code) }.pack('C*')
      end
      def self.narrow_code(code)
        return code if code < 0x80
        NARROW[code] || (code < 0xC0 ? LOW_OTHER : (code <= 0x4FF ? LETTER_OTHER : HIGH_OTHER))
      end
      # A regular expression over narrow text.
      def self.regex(source, options = 0) = Regexp.new(source.b, options | Regexp::NOENCODING)
      I = Regexp::IGNORECASE
      # Character classes, to be written inside [ ]: every blank, the blanks a word ends at (no byte order mark), letters of
      # Latin and Cyrillic, characters of another script.
      SPACE = ' \t\r\n\v\f\x1c-\x1f\x80\x81\x82'
      WORD_SPACE = ' \t\r\n\v\f\x1c-\x1f\x80\x81'
      LETTERS = '\x8a\xa0-\xcf'
      SCRIPT = '\x83\x85-\x88\x8b\x8e-\x91\xd0-\xff'

      def self.words(name) = WORDS.fetch(name).to_h { |word| [narrow(word), true] }.freeze
      def self.word_table(text) = text.split.to_h { |word| [word.b, true] }.freeze

      # ---- Names ----
      NEW_WORDS = words('new_words')
      GLUED_PASS = words('glued_pass')
      CLEAR_SET = words('clear_set')
      GLUED = words('glued').keys.freeze
      VARIANT = words('variant')
      VERBS = words('verbs')
      LABELS = words('labels')
      PASS_OWNER = words('pass_owner')
      STORES = words('stores')
      PIN_OWNER = words('pin_owner')
      NOT_KEY = words('not_key')
      NOT_TOKEN = words('not_token')
      AUTH_NAMES = words('auth_names')
      COOKIE_NAMES = words('cookie_names')
      USER_NAMES = words('user_names')
      TWO_WORDS = CLEAR_SET.reject { |word, _| %w[pwd password passwd passphrase passcode].include?(word) }.freeze
      PATTERNS = Privacy::PATTERNS.map(&:b).freeze
      ANY_PATTERN = regex(PATTERNS.map { |pattern| Regexp.escape(pattern) }.join('|'))
      EXCLUSIONS = Privacy::CATALOG['credentials']['exclusions'].map do |item|
        guards = item.fetch('unless_contains_patterns', []).map do |id|
          Privacy::CATALOG['credentials']['patterns'].find { |pattern| pattern['id'] == id }.fetch('contains').b
        end
        [regex('\A(?:' + item['regex'].delete_prefix('^').delete_suffix('$') + ')\z'), guards.freeze].freeze
      end.freeze
      SIGNED = Privacy::CATALOG['signed_url']['parameters'].to_h { |name| [name.b.downcase(:ascii).delete('-_.'), true] }.freeze

      # cls: C clear, S secret-like, A ambiguous, P pin, H authorization, K cookie, '' no credential name.
      Kind = Struct.new(:cls, :last, :plural, :upper, :owner, :name) do
        def clear_or_secret? = cls == 'C' || cls == 'S'
      end
      NONE = Kind.new('', '', false, false, false, '').freeze
      PASSWORD = Kind.new('C', 'password', false, false, false, '').freeze
      # Names repeat: what was read for one is kept, up to this many and only for names of an ordinary length.
      CACHE_NAMES = 2048
      CACHE_LENGTH = 160
      Cache = Struct.new(:kinds, :published)

      module_function

      def cache
        found = Thread.current[:traceai_credential_names] ||= Cache.new({}, {})
        found.kinds.clear if found.kinds.length > CACHE_NAMES
        found.published.clear if found.published.length > CACHE_NAMES
        found
      end
      def lower(text) = text.downcase(:ascii)
      def fold(text) = lower(text).delete('-_.')
      def digit_first?(text) = (code = text.getbyte(0)) && code >= 48 && code <= 57
      def digits?(text) = digit_first?(text) && text.match?(/\A[0-9]+\z/n)
      # Letters and digits in runs; a run also ends before a capital that follows a small letter.
      def segments(name)
        name.gsub(/([a-z])(?=[A-Z])/n, '\1 ').scan(/[A-Za-z0-9]+/n).map! { |word| lower(word) }
      end
      def components(path) = path.split(/[.\[\]]+/n).reject { |part| part.empty? || digits?(part) }
      def excluded?(folded)
        EXCLUSIONS.any? { |regex, guards| regex.match?(folded) && guards.none? { |guard| folded.include?(guard) } }
      end
      # Whether a name holds a catalog pattern: in one component, or in the whole name when no component is excluded.
      def published?(name)
        folded = fold(name)
        return false unless ANY_PATTERN.match?(folded)
        return read_published(name, folded) if name.bytesize > CACHE_LENGTH
        known = cache.published
        known.fetch(name) { known[name.dup.freeze] = read_published(name, folded) }
      end
      def read_published(name, folded)
        skip = false
        components(name).each do |part|
          part = fold(part)
          if excluded?(part)
            skip = true
          elsif ANY_PATTERN.match?(part)
            return true
          end
        end
        !skip && !excluded?(folded)
      end
      # Whether a name holds one of the words that decide together with the value.
      def new_name?(name)
        return false unless name.match?(/p(?:ass|wd|in)/in)
        components(name).any? do |part|
          !excluded?(fold(part)) && segments(part).any? { |word| NEW_WORDS[word] || GLUED_PASS[word] || NEW_WORDS[word[0...-1]] }
        end
      end
      # The class of a name. Its last component decides; an ending such as _PROD is dropped.
      def kind(name)
        return read_kind(name) if name.bytesize > CACHE_LENGTH
        known = cache.kinds
        known.fetch(name) { known[name.dup.freeze] = read_kind(name) }
      end
      def read_kind(name)
        name = name.sub(/\A-+/n, '')
        name = name.byteslice(1, name.bytesize) if name.start_with?('D') && name.include?('.')
        name = strip(name, '.[]-_')
        return NONE if name.bytesize < 2 || !(published?(name) || new_name?(name))
        folded = fold(name)
        return Kind.new('H', '', false, false, false, name).freeze if AUTH_NAMES[folded]
        return Kind.new('K', '', false, false, false, name).freeze if COOKIE_NAMES[folded]
        component_kind(name).freeze
      end
      def component_kind(name)
        parts = components(name)
        part = parts.last || name
        seg = segments(part)
        seg = segments(parts[-2]) + seg if parts.length > 1 && !seg.empty? && seg.all? { |word| VARIANT[word] } # pwd.old
        return NONE if seg.empty?
        upper = part.match?(/[A-Z]/n) && !part.match?(/[a-z]/n)
        ambiguous = Kind.new('A', seg.last, false, upper, false, name)
        return ambiguous if VERBS[seg.first] || parts.any? { |piece| segments(piece).any? { |word| LABELS[word] } }
        seg.pop while seg.length > 1 && (digits?(seg.last) || VARIANT[seg.last] || seg.last.match?(/\Av[0-9]{1,2}\z/n))
        purpose = seg.drop(1).index('for')
        seg = seg.first(purpose + 1) if purpose
        plural = seg.last.length > 3 && seg.last.end_with?('s') && !seg.last.end_with?('ss')
        seg[-1] = seg.last.chop if plural # api_keys, passwords
        bare = seg.last.sub(/[0-9]+\z/n, '')
        seg[-1] = bare unless bare.empty?
        last = seg.last
        return NONE if seg.last(2) == %w[public key] || last == 'publickey' || (seg.include?('sha') && %w[pin ping].include?(seg.first)) # certificate pins
        if (1..3).any? { |count| CLEAR_SET[seg.last(count).join] } || GLUED.any? { |word| last.end_with?(word) && !VERBS[last.delete_suffix(word)] }
          return Kind.new('C', last, plural, upper, false, name)
        end
        return Kind.new('C', 'pass', false, upper, true, name) if GLUED_PASS[last]
        before = seg.length > 1 ? seg[-2] : ''
        if last == 'pass'
          owner = (seg.length > 1 && (PASS_OWNER[before] || upper)) || parts[0...-1].any? { |piece| STORES[fold(piece)] }
          return Kind.new(owner ? 'C' : 'A', 'pass', plural, upper, owner ? true : false, name)
        end
        if last == 'pin'
          owner = PIN_OWNER[before] || (parts.length > 1 && PIN_OWNER[segments(parts[-2]).last || ''])
          return Kind.new('P', 'pin', plural, upper, owner ? true : false, name)
        end
        return Kind.new('S', last, plural, upper, !before.empty?, name) if %w[token secret auth].include?(last) && !plural && !NOT_TOKEN[before] && !NOT_TOKEN[seg.first]
        return Kind.new('S', last, plural, upper, true, name) if last == 'key' && !before.empty? && !NOT_KEY[before] && !plural && (upper || part.include?('-'))
        return Kind.new('S', last, plural, upper, true, name) if %w[session signature].include?(last) && part.include?('-') && !before.empty?
        return Kind.new('S', last, plural, upper, false, name) if %w[credential sid jsessionid phpsessid].include?(last) && before.empty?
        Kind.new('A', last, plural, upper, NOT_KEY[before] ? true : false, name)
      end
      # The same name with an owner or in another class.
      def as_kind(kind, cls, owner = true) = Kind.new(cls, kind.last, false, kind.upper, owner, kind.name).freeze

      # ---- Values ----
      def strip(text, chars) = rstrip(lstrip(text, chars), chars)
      def lstrip(text, chars)
        at = 0
        at += 1 while at < text.bytesize && chars.include?(text.byteslice(at, 1))
        at.zero? ? text : text.byteslice(at, text.bytesize)
      end
      def rstrip(text, chars)
        stop = text.bytesize
        stop -= 1 while stop.positive? && chars.include?(text.byteslice(stop - 1, 1))
        stop == text.bytesize ? text : text.byteslice(0, stop)
      end
      SENTENCE_MARKS = '.,;:!?'.b.freeze
      def bare(value) = value.end_with?('.', ',', ';', ':', '!', '?') ? rstrip(value, SENTENCE_MARKS) : value

      KEY_CHAR = '[A-Za-z0-9_-]'
      MIXED_KEY = '(?=' + KEY_CHAR + '{0,79}[A-Z])(?=' + KEY_CHAR + '{0,79}[a-z])(?=' + KEY_CHAR + '{0,77}[A-Za-z][0-9][A-Za-z])'
      MODEL_KEYS = 'gsk_' + MIXED_KEY + '[A-Za-z0-9]{52}|xai-' + MIXED_KEY + KEY_CHAR + '{80}|r8_' + MIXED_KEY + KEY_CHAR + '{37}' \
                   '|tgp_v1_' + MIXED_KEY + KEY_CHAR + '{43}|(?<![/.-])pa-' + MIXED_KEY + KEY_CHAR + '{43}' \
                   '|hf_(?=[A-Za-z0-9]{0,32}[A-Z]{2})(?=[A-Za-z0-9]{0,33}[a-z])[A-Za-z0-9]{34}' \
                   '|fw_(?=[A-Za-z]{0,23}[0-9])(?=[A-Z0-9]{0,23}[a-z])(?=[A-Za-z0-9]{0,22}(?:[A-Z]{2}|[0-9][a-z]))(?=[a-z0-9]{0,23}[A-Z])' \
                   '(?:[A-Za-z0-9]{24}|[A-Za-z0-9]{22})' \
                   '|(?:csk-|pplx-)(?=[A-Z0-9]{0,59}[a-z])(?=[A-Za-z]{0,59}[0-9])[A-Za-z0-9]{48,60}'
      # The shapes that are hidden under any name: [what the text must hold, the shape, ignore case]. JSON web tokens and
      # private key blocks are read by position (token_runs, key_blocks), not by a regular expression.
      SHAPE_SOURCES = [
        [%w[sk-], 'sk-[A-Za-z0-9_-]{20,}', 0],
        [%w[AKIA ASIA], '(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_])', 0],
        [nil, '(?:Bearer|Basic)[' + SPACE + ']+[A-Za-z0-9+/_=-]{8,}', I],
        [%w[k-live k_live k-test k_test k-prod k_prod], '(?:sk|pk|rk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}', 0],
        [%w[ghp_ gho_ ghu_ ghs_ ghr_], 'gh[pousr]_[A-Za-z0-9]{36,}', 0],
        [%w[github_pat_], 'github_pat_[A-Za-z0-9_]{20,}', 0],
        [%w[xox], 'xox[abprs]-[A-Za-z0-9-]{10,}', 0],
        [%w[AIza], 'AIza[0-9A-Za-z_-]{35}', 0],
        [%w[glpat-], 'glpat-[A-Za-z0-9_-]{20,}', 0],
        [%w[gsk_ xai- r8_ tgp_v1_ pa- hf_ fw_ csk- pplx-], '(?:' + MODEL_KEYS + ')(?!' + KEY_CHAR + ')', 0],
        [nil, 'Bearer[ \t]+(?=[A-Za-z0-9._~+/=-]*[0-9])[A-Za-z0-9._~+/=-]{16,}', I]
      ].freeze
      SHAPES = SHAPE_SOURCES.map { |hint, source, option| [hint, CredentialRule.regex('(?<![A-Za-z0-9_])(?:' + source + ')', option)].freeze }.freeze
      WHOLE_SHAPE = regex('\A(?:' + (SHAPE_SOURCES.map { |_, source, option| option.zero? ? '(?:' + source + ')' : '(?i:' + source + ')' } +
                                     ['eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}']).join('|') + ')\z')
      KEY_BEGIN = /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/n
      KEY_END = /-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/n
      OTHER_KEY_BEGIN = /-----BEGIN [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----/n
      OTHER_KEY_END = /\G-----END [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----/n
      KEY_BLANKS = SPACE + '\\\\nr'
      KEY_BODY = regex('\G[' + KEY_BLANKS + ']*(?:[A-Za-z0-9+/]{16}|([A-Za-z-]+: ))')
      KEY_BODY_INLINE = regex('[' + KEY_BLANKS + '][A-Za-z0-9+/]{16}')
      KEY_HEADER_LINES = 64 # how many lines such as "Version: 1" may stand before the key material, and how much of each is read
      KEY_LINE = 1024
      # The [start, stop] of every known shape in a text, one shape after the other.
      def shape_runs(text)
        runs = token_runs(text) + key_blocks(text)
        SHAPES.each do |hints, shape|
          position = hints.nil? || hints.any? { |hint| text.include?(hint) } ? 0 : nil
          while position && text.byteindex(shape, position)
            start, position = $~.byteoffset(0)
            runs << [start, position]
          end
        end
        runs
      end
      # JSON web tokens, in time linear in the text: three segments between dots, "eyJ" and 8 or more characters first.
      def token_runs(text)
        runs = []
        return runs unless text.include?('eyJ')
        position = 0
        while text.byteindex(/[A-Za-z0-9_.-]+/n, position)
          base, position = $~.byteoffset(0)
          run = $~[0]
          next unless run.include?('eyJ') && run.count('.') >= 2
          pieces = run.split('.', -1)
          starts = []
          offset = base
          pieces.each { |piece| starts << offset; offset += piece.bytesize + 1 }
          index = 0
          while index + 2 < pieces.length
            first = pieces[index]
            at = first.bytesize >= 11 && pieces[index + 1].bytesize >= 8 && pieces[index + 2].bytesize >= 8 ? first.index(/(?<![A-Za-z0-9_])eyJ/n) : nil
            if at && first.bytesize - at >= 11
              runs << [starts[index] + at, starts[index + 2] + pieces[index + 2].bytesize]
              index += 3
            else
              index += 1
            end
          end
        end
        runs
      end
      # Private key blocks up to their END line, or to the end of the text. Kinds of keys that the catalog does not list are a
      # block only when key material follows, so that a sentence can name the header.
      def key_blocks(text)
        runs = []
        return runs unless text.include?('PRIVATE KEY')
        position = 0
        while text.byteindex(KEY_BEGIN, position)
          start, position = $~.byteoffset(0)
          position = text.byteindex(KEY_END, position) ? $~.byteoffset(0)[1] : text.bytesize
          runs << [start, position]
        end
        position = 0
        listed = runs.dup
        while text.byteindex(OTHER_KEY_BEGIN, position)
          start, after = $~.byteoffset(0)
          listed.shift while !listed.empty? && listed.first[1] <= start
          if !listed.empty? && listed.first[0] <= start # inside a block that is hidden already
            position = listed.first[1]
            next
          end
          unless key_body?(text, after)
            position = start + 1
            next
          end
          position = text.byteindex('-----END ', after) || text.bytesize
          position = $~.byteoffset(0)[1] if text.byteindex(OTHER_KEY_END, position)
          runs << [start, position]
        end
        runs
      end
      def key_body?(text, at)
        KEY_HEADER_LINES.times do
          return false unless text.byteindex(KEY_BODY, at)
          return true unless $~[1]
          at = $~.byteoffset(0)[1]
          line = text.byteslice(at, KEY_LINE)
          stop = line.index(/[\r\n]/n)
          return true if (stop ? line.byteslice(0, stop) : line).match?(KEY_BODY_INLINE)
          return false unless stop
          at += stop
        end
        false
      end
      # A value that is a known shape as a whole.
      def shape?(value) = WHOLE_SHAPE.match?(value)
      def known?(value)
        value = bare(value)
        shape?(value) || (value.start_with?('-----BEGIN') && key_blocks(value).include?([0, value.bytesize]))
      end

      UUID = /\A[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\z/n
      ANY_UUID = /[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}/n
      MAIL = /\A[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\z/n
      # Neighbours letter-digit, digit-letter and lower-upper.
      def changes(value) = value.scan(/[A-Za-z](?=[0-9])|[0-9](?=[A-Za-z])|[a-z](?=[A-Z])/n).length
      def ascii_word?(value) = value.match?(/\A[!-~]+\z/n)
      def symbol_inside?(value) = value.match?(/\A.+[!@#$%^&*].+\z/mn)
      def three_kinds?(value) = value.match?(/[a-z]/n) && value.match?(/[A-Z]/n) && value.match?(/[0-9]/n)
      # One run of characters that is a credential by its look alone.
      def token?(value)
        value = bare(value)
        return false if value.bytesize < 8 || !ascii_word?(value)
        return true if shape?(value)
        return false unless value.match?(/[0-9]/n) # every other look needs a digit
        return false if value.start_with?('./', '~/', 'http://', 'https://') || value.match?(%r{/[^/]*\.[A-Za-z][A-Za-z0-9]{0,4}\z}n) || MAIL.match?(value)
        value.scan(/[A-Za-z0-9]{16,}/n) do |run|
          return true if run.match?(/[0-9]/n) && run.match?(/[A-Za-z]/n) && changes(run) * 5 >= run.bytesize
        end
        return false unless three_kinds?(value)
        return true if value.bytesize >= 20 && value.match?(%r{\A[A-Za-z0-9+/=_-]+\z}n) && changes(value) * 4 >= value.bytesize
        value.bytesize <= 64 && symbol_inside?(value) && changes(value) >= 3
      end
      # A hash with a word, a path or a prefix in front, or a 0x number: it names a thing.
      def digest?(value)
        return true if value.match?(/\A(?:0[xX]|sha(?:1|256|384|512)[:-])/n)
        run = ''
        value.scan(/[A-Za-z0-9]+/n) { |word| run = word if word.bytesize > run.bytesize }
        run.bytesize >= 16 && run.match?(/\A(?:[0-9a-f]+|[0-9A-F]+)\z/n) &&
          value.split(/[^A-Za-z0-9]+/n).any? { |piece| piece != run && piece.match?(/\A[A-Za-z]{2,}\z/n) }
      end
      # A name built of words: half of its characters stand in words of three or more letters with a vowel.
      def wordy?(value)
        count = 0
        value.scan(/[A-Za-z][a-z]{2,}/n) { |word| count += word.bytesize if word.match?(/[aeiouyAEIOUY]/n) }
        count * 2 >= value.count('A-Za-z0-9') || value.match?(/\A(?:SHA|MD)[0-9]+with/n)
      end
      # For ambiguous names: a known shape, or a token that is no digest, no name made of words and no time. A session or a key
      # with a kind (cache key) may be a plain hexadecimal id.
      def ambiguous_value?(value, kind)
        value = bare(value)
        return true if known?(value)
        return false if !token?(value) || digest?(value) || wordy?(value) || date_like?(value)
        return false if value.match?(/\A(?:[0-9a-f-]+|[0-9A-F-]+)\z/n) && (kind.owner || kind.last == 'session' || kind.name.match?(/session[_-]?id\Z/in))
        %w[pass pin].include?(kind.last) || value.match?(/[A-Za-z0-9]{16}/n) || (value.bytesize >= 20 && !value.match?(/[!@#$%^&*]/n))
      end
      # For secret-like names: a UUID, or 8 or more letters and digits mixed; symbols only when the value is tight or quoted.
      def weak?(value, tight = false)
        return false if value.end_with?('...') # shown cut already
        value = bare(value)
        return true if UUID.match?(value) || (token?(value) && !digest?(value) && !wordy?(value))
        return false if value.bytesize < 8 || !ascii_word?(value) || date_like?(value) || MAIL.match?(value) || value.start_with?('0x') || value.match?(/[()\[\]{}<>"'`$]/n)
        return true if value.match?(/\A(?:[a-z]{20,}|[0-9]{24,})\z/n)
        return false if !value.match?(/[A-Za-z][0-9]|[0-9][A-Za-z]/n) || name_with_number?(value)
        value.match?(/\A[A-Za-z0-9]+\z/n) || value.match?(%r{\A[A-Za-z0-9+/]{8,}={1,2}\z}n) || (tight && !value.match?(%r{\A[A-Za-z]+(?:[-_./:][A-Za-z0-9.]+)+\z}n))
      end
      def name_with_number?(value) = value.match?(/\A(?:[A-Za-z][a-z]{2,}(?:[A-Z][a-z]{2,})+[0-9]{0,4}|[A-Z][a-z]{3,}[0-9]{1,4})\z/n) && wordy?(value)

      ALGORITHMS = words('algorithms')
      PASSWORD_WORDS = words('password_words')
      NOUNS = words('nouns')
      PLAIN = words('plain')
      FIXED = words('states').merge(words('types')).freeze
      FIXED_OR_PASSWORD = FIXED.merge(PASSWORD_WORDS).freeze
      SENTENCE = words('sentence')
      KEY_DUMMY = words('key_dummy')
      ROOTS = words('roots')
      NO_WORDS = {}.freeze
      DATE = /\A(?:[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?(?![0-9A-Za-z-])|[0-9]{4}-[0-9]{2}-[0-9]{2}T)/n
      AMOUNT = /\A[0-9]+(?:[.,][0-9]+)*(?:%|ms|s|m|h|d|x|px|kb|mb|gb|min|sec|chars)?\z/in
      DATE_ENDING = %r{[-/_.][0-9]{4}-[0-9]{2}-[0-9]{2}\Z}n
      def date_like?(value)
        return true if digit_first?(value) && (DATE.match?(value) || (AMOUNT.match?(value) && !digits?(value)))
        value.bytesize > 10 && value.include?('-') && DATE_ENDING.match?(value)
      end
      TEMPLATE = regex('\$\{([^{}]*)\}|\$\([^()]*\)?|\$\{?[A-Za-z_][A-Za-z0-9_]*(?:(?:->|::)[A-Za-z0-9_]+|\[[^\]]*\]?|:[A-Za-z_][A-Za-z0-9_]*)*\}?|\$[0-9]' \
                       '|\{\{[^{}]*\}\}|\{[A-Za-z_][A-Za-z0-9_.]*(?:\[[^\]]*\]|\([^()]*\))?(?:![rsa])?(?::[^{}]{0,12})?\}|\#\{[^{}]*\}|\\\\\([^()]*\)|%\([^()]*\)s?' \
                       '|%[A-Za-z_][A-Za-z0-9_.:()]*%|%[a-z](?![A-Za-z0-9])|%[0-9](?![A-Za-z0-9])|@[A-Za-z_][A-Za-z0-9_.]*@|<%[^%]*%>')
      DEFAULT_IN_TEMPLATE = /\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}]+)\}/n
      # Only a template: next to nothing is left when the variables are taken out. ${NAME:-word} holds a value.
      def template?(value)
        return true if value.start_with?('`') && value.bytesize > 1
        return false unless value.match?(/[$%{@\\]/n) && TEMPLATE.match?(value)
        default = DEFAULT_IN_TEMPLATE.match(value)&.[](1)
        return false if default && default.bytesize > 3 && !PLAIN[lower(default)] && !default.start_with?('?', '+')
        value.gsub(TEMPLATE, '').count('A-Za-z0-9') < 4
      end
      IN_BRACKETS = /\A(?:<[^<>]*>|\{[^{}]*\}|\[[^\[\]]*\]|\([^()]*\))\z/n
      MASK = regex('\A(?:([*xX.\-_#])\1*|[\x8e\x8f*.]+)\z')
      TOOL_WORD = %r{\A(?:\^[A-Z]+\^?|(?:FILE|PASS|FUZZ|USER|KEY|VALUE|STRING)[0-9]?)\z|\A/\^}n
      # Nothing secret can be read here: empty, a state or type word, a template, a mask, the name of an algorithm.
      def placeholder?(value, words)
        text = strip(value, " \t")
        return true if text.end_with?('...') && text.bytesize < 12
        text = bare(text)
        folded = lower(text)
        return true if text.bytesize < 2 || words[folded] || ALGORITHMS[folded] || folded.start_with?('enc[', '!vault', '!secret', '!ref', '!env', '!sub') || template?(text)
        if text.start_with?('<', '{', '[', '(') && IN_BRACKETS.match?(text)
          inner = text.byteslice(1, text.bytesize - 2)
          return !mixed?(inner) || kind(inner).cls != '' || template?(inner)
        end
        return folded.start_with?('your-', 'your_', 'your ', 'my-api-key', 'enter ', 'insert ') if text.match?(/\A[a-wyz0-9]/n)
        text.match?(%r{\A[|>\-+?!/.\\*]{0,3}\z}n) || MASK.match?(text) || TOOL_WORD.match?(text) || # block marks of YAML and dashes; the words of tools
          folded.start_with?('your-', 'your_', 'your ', 'my-api-key', 'enter ', 'insert ')
      end
      NOT_IN_PASSWORD = regex('[^!-~' + LETTERS + ']')
      LETTER_NEXT_TO_DIGIT = regex('[A-Za-z' + LETTERS + '][0-9]|[0-9][A-Za-z' + LETTERS + ']')
      # The weaker look, for clear names only: hunter2, p@ssword.
      def mixed?(value)
        value = bare(value)
        return false if value.bytesize < 5 || !value.match?(/[A-Za-z]/n) || NOT_IN_PASSWORD.match?(value) || ALGORITHMS[lower(value)] || date_like?(value)
        return true if token?(value) || UUID.match?(value)
        return false if value.bytesize < 6
        LETTER_NEXT_TO_DIGIT.match?(value) || (symbol_inside?(value) && !MAIL.match?(value) && !value.match?(/\A(?:[@&*]|[A-Z]&[A-Z])/n))
      end
      SECRET_NOUNS = word_table('password passwd secret token key credentials apikey pwd')
      # db-password, access-key-id, RESET_PASSWORD: the name of a secret, not the secret.
      def names_a_secret?(value)
        value = rstrip(value, ',;)!.')
        return false unless value.match?(%r{\A[A-Za-z_./:@ -]+\z}n)
        parts = segments(value)
        parts.length > 1 && parts.any? { |word| SECRET_NOUNS[word] }
      end
      # A file or folder, or the address of a secret in a vault.
      def path?(value)
        return true if value.match?(%r{\A(?:file|vault|op|env|arn|ref\+[a-z0-9]+|awssm|gcpsm|keyvault|doppler|secretsmanager|ssm):[A-Za-z/_]}n)
        return false unless value.match?(%r{[/\\.]}n)
        return false if token?(value.byteslice((value.rindex('/') || -1) + 1, value.bytesize)) || !value.match?(%r{\A[A-Za-z0-9_.,:$~@%+\\/{}-]+\z}n) || token?(value)
        value.match?(%r{\A(?:(?:~|\.\.?)[/\\]|[A-Za-z]:[/\\][A-Za-z_]|\$[A-Za-z_\{][A-Za-z0-9_\}]*[/\\]|/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?\z)}n) ||
          value.match?(%r{\A(?:[a-z_][a-z0-9_-]*(?:/[a-z_][a-z0-9_.-]*){2,}|[A-Za-z0-9_./-]+\.(?:pem|key|crt|cer|p12|pfx|jks|pub|ppk|txt|json|gpg))\z}n)
      end
      def folder?(value) = value.match?(%r{\A(?:[/~.]|\z)|[/\\]}n) || path?(value)
      IDENTIFIER = '[A-Za-z_$][A-Za-z0-9_$]*'
      TYPE_IN_BRACKETS = /\A[A-Za-z_][A-Za-z0-9_.]*(?:\[[A-Za-z_(\[]|<[A-Z a-z])/n
      TYPE_NAME = regex('\A(?:(?:Uint|Int|Float|BigInt|Utf)[0-9]+(?:Array|String)?\Z|' + IDENTIFIER + '\?\Z)')
      MEMBER_PATH = regex('\A' + IDENTIFIER + '(?:(?:\.|\?\.|->|::|!\.|\?->)' + IDENTIFIER + ')*')
      # Code that names a value instead of holding it. value: the word; rest: the text from the word on.
      def reference?(value, rest, name)
        value = rstrip(value, ',;)!?')
        return true if value.match?(/\A[&*]'?[A-Za-z_]/n) # &str, *string, a YAML alias
        return true if value.match?(/\A[A-Za-z_]/n) && TYPE_IN_BRACKETS.match?(rest) # Optional[str], Vec<String>
        return true if TYPE_NAME.match?(value)
        path = MEMBER_PATH.match(value)&.[](0)
        return false unless path
        after = rest.byteslice(path.bytesize, 5) || ''
        return true if after.start_with?('(', '`') || after.match?(/\A\[(?:["':$A-Za-z_-]|[0-9]{1,3}\])/n)
        return false unless path.bytesize == value.bytesize
        return true if rest.byteslice(path.bytesize, rest.bytesize).match?(/\A *\| *(?:undefined|null|None|string|str)(?![A-Za-z0-9_])/n) # a type or nothing
        folded = fold(value)
        return true if folded == fold(components(name).last || '') || folded == fold(name)
        parts = path.split(/\?\.|!\.|\?->|->|::|\./n).reject(&:empty?)
        return true if parts.length > 1 && (!path.match?(/[0-9]/n) || ROOTS[parts.first] || kind(parts.last).clear_or_secret?)
        names_a_secret?(value)
      end
      ANOTHER_SCRIPT = regex('[' + SCRIPT + ']')
      ANY_BLANK = regex('[' + WORD_SPACE + ']')
      WORD = regex('[^' + WORD_SPACE + ']+')
      LAST_MARK = regex('[.?\x90\x91][' + WORD_SPACE + ']*\z')
      WORD_MARKS = '.,;:!?'.b.concat(0x8C.chr, 0x8D.chr, '"\'()').freeze
      # Text for a person: more than one word, and it ends like a sentence, has a small word of a sentence or names the password.
      def label?(value)
        return true if !value.ascii_only? && ANOTHER_SCRIPT.match?(value)
        return false unless ANY_BLANK.match?(value)
        words = value.scan(WORD)
        return false if words.length < 2 || words.any? { |word| mixed?(word) && !word.match?(/\A[0-9]+[a-z]{1,5}\z/n) }
        return true if LAST_MARK.match?(value)
        plain = true
        words.each do |word|
          word = strip(lower(word), WORD_MARKS)
          return true if SENTENCE[word] || PASSWORD_WORDS[word]
          plain &&= PLAIN[word]
        end
        plain ? true : false
      end
      RULE_WORDS = FIXED.merge(word_table('bail confirmed min max')).freeze
      # required|min:8 : a validation rule.
      def rules?(value)
        value.match?(/\A[a-z_]+(?::[^|]*)?(?:[|][a-z_]+(?::[^|]*)?)+\z/n) && (RULE_WORDS[lower(value[/\A[^|:]*/n])] ? true : false)
      end
      def pin_value?(value, kind)
        value = bare(strip(value, " \t"))
        kind.owner && value.bytesize.between?(4, 8) && digits?(value)
      end
      def pass_number?(value) = value.match?(%r{\A(?:[0-9]{1,5}|[0-9]+[.,/][0-9]+)\z}n)
      # A value in quotes, or a string in JSON or an attribute: hidden or not.
      def quoted_value?(value, kind)
        case kind.cls
        when 'P' then return pin_value?(value, kind) || ambiguous_value?(value, kind)
        when 'S' then return weak?(value, true)
        when 'C' then nil
        else return ambiguous_value?(value, kind)
        end
        number = digits?(value)
        return false if %w[key apikey token].include?(kind.last) && KEY_DUMMY[lower(value)]
        return false if placeholder?(value, FIXED_OR_PASSWORD) || label?(value) || rules?(value) || path?(value) || names_a_secret?(value) || (date_like?(value) && !number)
        return false if kind.last == 'pwd' && folder?(value)
        return false if kind.last == 'pass' && (pass_number?(value) || (!kind.upper && value.scan(WORD).length > 1))
        !(number && (value.bytesize < 3 || (kind.plural && kind.last != 'passcode')))
      end
      # A number under a new name: a PIN with an owner, a password of digits.
      def number_value?(value, kind)
        digits?(value) && ((kind.cls == 'P' && pin_value?(value, kind)) ||
          (kind.cls == 'C' && !kind.plural && value.bytesize >= (kind.last == 'pass' ? 6 : 4)))
      end
      # The kind of a name beside a member that names a user: its pass is a password and its pin has an owner.
      def beside_user(kind)
        return as_kind(kind, 'C') if kind.last == 'pass' && kind.cls == 'A'
        kind.cls == 'P' ? as_kind(kind, 'P') : kind
      end

      # ---- Values of names in structured data (attributes, object members, headers, query values) ----
      # Whether the value under a name that holds no catalog pattern is a credential. true, false, nil and containers never are.
      def hides?(name, value, user = false)
        return false unless new_name?(name = narrow(Config.utf8(name)))
        kind = kind(name)
        return false if kind.cls.empty?
        kind = beside_user(kind) if user
        klass = Codec.type(value)
        return number_value?(value.to_s, kind) if [Integer, Float].include?(klass)
        klass == String && !value.empty? && quoted_value?(narrow(Config.utf8(value)), kind)
      end
      USER_NAME = /\A(?:user|user_?name|login|e-?mail|uid|usr|user_?id)\z/i
      # Whether a mapping holds a name that needs one beside it (pass, pin) and a member that names a user.
      def names_user?(members)
        names = members.each_key.map { |name| Codec.type(name) == Symbol ? name.name : name }.select { |name| Codec.type(name) == String }
        return false unless names.any? { |name| name.match?(/p(?:ass|in)/i) }
        members.any? do |name, value|
          name = name.name if Codec.type(name) == Symbol
          Codec.type(name) == String && USER_NAME.match?(name) && Codec.type(value) == String && !value.empty? && !value.include?(' ')
        end
      rescue ArgumentError, EncodingError # a name in no readable encoding
        false
      end
    end
  end
end
