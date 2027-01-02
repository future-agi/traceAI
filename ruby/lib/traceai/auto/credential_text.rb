# frozen_string_literal: true
require_relative 'credential_rule'
module TraceAI
  module Auto
    module CredentialRule
      # ---- Edits ----
      # Every step reads the original text and returns edits [start, stop, replacement] in character positions. They are
      # merged once and written once: a text without an edit stays as it is, byte for byte.
      module_function

      # The edits of a text: a JSON document by its members, anything else as text. known, when given, is called with every
      # text that is read (the document, each decoded string and name in it) and returns the runs of known secrets there.
      def edits(source, known = nil)
        Document.new(narrow(source), source, known).edits
      end
      # Edits in order of start, the longest first. Edits that overlap are one over their union, with the first replacement.
      def merge(edits)
        merged = []
        unless edits.each_cons(2).all? { |first, second| first[1] <= second[0] && first[0] < second[0] } # in order already
          edits = edits.each_with_index.sort_by { |edit, index| [edit[0], -edit[1], -edit[2].bytesize, index] }.map(&:first)
        end
        edits.each do |start, stop, replacement|
          if !merged.empty? && start < merged.last[1]
            merged.last[1] = stop if stop > merged.last[1]
          else
            merged << [start, stop, replacement]
          end
        end
        merged
      end
      def apply(text, edits)
        return text if edits.empty?
        # Characters of one width: a position is a place in the string whatever the text holds.
        width = text.ascii_only? ? 1 : 4
        source = width == 1 ? text : text.encode(Encoding::UTF_32LE)
        out = String.new(encoding: source.encoding)
        copied = 0
        merge(edits).each do |start, stop, replacement|
          out << source.byteslice(copied * width, (start - copied) * width) << (width == 1 ? replacement : replacement.encode(source.encoding, Encoding::US_ASCII))
          copied = stop
        end
        out << source.byteslice(copied * width, source.bytesize)
        width == 1 ? out : out.encode(Encoding::UTF_8)
      end

      # Where the characters of an unescaped text came from. An event is one escape: the character it became (count 1) or
      # nothing (count 0) at a position of the new text, and its place in the old one.
      class Origin
        def initialize
          @at = []
          @count = []
          @start = []
          @stop = []
        end
        def add(at, count, start, stop)
          @at << at
          @count << count
          @start << start
          @stop << stop
        end
        def empty? = @at.empty?
        def start(position) = locate(position, @start) # also of the end of the text
        def stop(position) = locate(position - 1, @stop) # of the character before position

        private

        def locate(position, places)
          index = (@at.bsearch_index { |at| at > position } || @at.length) - 1
          shift = places.equal?(@stop) ? 1 : 0
          return position + shift if index.negative?
          return places[index] if @count[index] == 1 && @at[index] == position
          @stop[index] + position - @at[index] - @count[index] + shift
        end
      end

      # ---- Views: the same text with one level of escapes undone ----
      VIEWS = 4
      ESCAPE = regex('\\\\u([0-9A-Fa-f]{4})|\\\\x([0-9A-Fa-f]{2})|\\\\(["\'/\\\\nrt`])|%([2-7][0-9A-Fa-f])|&(quot|amp|lt|gt|apos|nbsp|#[0-9]{1,5}|#x[0-9A-Fa-f]{1,5});' \
                     '|(\x1b\[[0-9;]{0,16}m|[\x82\x83]|</?(?:b|strong|i|em|u|code|span|font|kbd)(?:[ \t][^<>]{0,200})?>)|([\x80\x84-\x88])')
      SPECIAL = {WIDE_BLANK => ' ', GUILLEMET => '"', DOUBLE_QUOTE => '"', SINGLE_QUOTE => "'", WIDE_EQUALS => '=', WIDE_COLON => ':'}.transform_keys { |code| [code].pack('C') }.freeze
      ENTITIES = {'quot' => '"', 'amp' => '&', 'lt' => '<', 'gt' => '>', 'apos' => "'", 'nbsp' => ' '}.freeze
      CONTROL = {'n' => "\n", 'r' => "\r", 't' => "\t"}.freeze
      WIDE_SPACE = [WIDE_BLANK].pack('C').freeze
      # [the unescaped text, its Origin], or nil when nothing was undone.
      def undo(text)
        return unless text.match?(ESCAPE)
        origin = Origin.new
        shift = 0
        out = text.gsub(ESCAPE) do |escape|
          match = $~
          start = match.begin(0)
          written = unescaped(match)
          next escape unless written
          origin.add(start - shift, written.bytesize, start, start + escape.bytesize)
          shift += escape.bytesize - written.bytesize
          written
        end
        [out, origin] unless origin.empty?
      end
      def unescaped(match)
        if (hex = match[1] || match[2] || match[4])
          code = hex.to_i(16)
        elsif (short = match[3])
          return CONTROL[short] || short
        elsif (entity = match[5])
          return ENTITIES[entity] if ENTITIES.key?(entity)
          code = entity.start_with?('#x') ? entity.byteslice(2, 5).to_i(16) : entity.byteslice(1, 5).to_i
        elsif match[6]
          return ''
        else
          return SPECIAL.fetch(match[7])
        end
        return WIDE_SPACE if code == 160
        code.chr if code.between?(32, 126)
      end

      # ---- One view of a text ----
      class Text
        R = CredentialRule
        MARK = REDACTED
        MARK_SIZE = MARK.bytesize
        # Reading ahead of a value, a line or a bracket is free up to this many times the text's length. After that (a text
        # that repeats an unclosed value, never an ordinary one) each look ahead is short, so the whole read stays linear.
        LOOKAHEAD = 4
        SHORT_LOOK = 128
        NAME_LIMIT = 128

        def initialize(text)
          @text = text
          @size = text.bytesize
          @work = @size * LOOKAHEAD + 65_536
          @line_start = 0
          @line_stop = -1
          @returns = text.include?("\r")
        end

        # ---- Places ----
        def at?(position, part) = position >= 0 && @text.byteslice(position, part.bytesize) == part
        def byte(position) = position.negative? ? nil : @text.getbyte(position)
        def slice(from, to) = to > from ? @text.byteslice(from, to - from) : ''
        def blank?(position) = (code = byte(position)) == 32 || code == 9
        TABLES = Hash.new { |tables, source| tables[source] = (pattern = R.regex('[' + source + ']'); Array.new(256) { |code| pattern.match?([code].pack('C')) }.freeze) }
        SPACES = TABLES[SPACE]
        ALNUM = TABLES['A-Za-z0-9']
        LETTER = TABLES['A-Za-z']
        NAMES = TABLES['A-Za-z0-9_.\-\[\]']
        PLAIN_NAMES = TABLES['A-Za-z0-9_.\-']
        def space?(position) = (code = byte(position)) ? SPACES[code] : false
        def alnum?(position) = (code = byte(position)) ? ALNUM[code] : false
        def letter?(position) = (code = byte(position)) ? LETTER[code] : false

        # How far a look ahead may go: to want, or a short way when the text has used up its reading. What was read is taken
        # off with used.
        def reach(from, want) = @work.positive? ? want : [want, from + SHORT_LOOK].min
        def used(from, to)
          @work -= to - from
          to
        end
        # A value that was only read a short way is hidden to the end of its word.
        def full_length(edits)
          edits.map { |start, stop, mark| [start, stop - start >= SHORT_LOOK ? next_stop(stop) : stop, mark] }
        end

        def locate(position)
          return if @line_start <= position && position <= @line_stop
          @line_first = nil
          @line_start = position.zero? ? 0 : (@text.rindex("\n", position - 1) || -1) + 1
          if @returns && position.positive?
            carriage = (@text.rindex("\r", position - 1) || -1) + 1
            @line_start = carriage if carriage > @line_start
          end
          @line_stop = @text.index(@returns ? /[\r\n]/n : "\n", position) || @size
        end
        def line_end(position)
          locate(position)
          @line_stop
        end
        def line_start(position)
          locate(position)
          @line_start
        end
        def blanks(position, most = NAME_LIMIT)
          stop = position + most
          position += 1 while position < stop && ((code = @text.getbyte(position)) == 32 || code == 9)
          position
        end
        def all_blanks(position) = blanks(position, @size + 1)
        def blanks_back(position)
          stop = position - NAME_LIMIT
          position -= 1 while position > stop && position >= 0 && ((code = @text.getbyte(position)) == 32 || code == 9)
          position
        end
        def quote_at(position)
          case byte(position)
          when 34 then at?(position, '"""') ? '"""' : '"'
          when 39 then at?(position, "'''") ? "'''" : "'"
          when 96 then '`'
          else ''
          end
        end
        def quote_before(position)
          case byte(position - 1)
          when 34 then '"'
          when 39 then "'"
          when 96 then '`'
          else ''
          end
        end
        # The closing quote after position, or nil. With a plain quote a backslash skips the next character, and a quote that is
        # not closed within three lines is none.
        QUOTE_STOPS = {'"' => /["\\\n]/n, "'" => /['\\\n]/n, '`' => /[`\\\n]/n}.freeze
        def close_of(quote, position, limit)
          if quote.bytesize > 1
            found = @text.index(quote, position)
            used(position, found || @size)
            return found && found < limit ? found : nil
          end
          stops = QUOTE_STOPS[quote]
          start = position
          lines = 0
          while position < limit
            position = @text.index(stops, position) || @size
            break if position >= limit
            code = @text.getbyte(position)
            return used(start, position) unless [10, 92].include?(code)
            lines += 1 if code == 10
            break if lines > 3
            position += code == 10 ? 1 : 2
          end
          used(start, position)
          nil
        end
        # The same for the quote that is open around a pair. Every pair up to the closing quote has the same one.
        def closing(quote, position, limit)
          unless @closing_quote == quote && @closing_from <= position && position <= @closing_at
            @closing_quote = quote
            @closing_from = position
            stop = line_end(position)
            @closing_at = close_of(quote, position, stop)
            @closed = !@closing_at.nil?
            @closing_at ||= stop
          end
          @closing_at if @closed && @closing_at < limit
        end
        SEPARATOR = /===?|!==?|:=|=>|=|:/n
        AT_SEPARATOR = /\G(?:===?|!==?|:=|=>|=|:)/n
        # Whether a name and a separator start here (blanks and one quote before the name are allowed).
        def pair_ahead?(position)
          position = blanks(position)
          quote = quote_at(position)
          position += quote.bytesize
          stop = position
          stop += 1 while stop - position < NAME_LIMIT && (code = @text.getbyte(stop)) && NAMES[code]
          return false if stop == position || !(LETTER[code = @text.getbyte(position)] || code == 95 || code == 45)
          stop += quote.bytesize if !quote.empty? && at?(stop, quote)
          stop = blanks(stop, 8)
          return false if at?(stop, '://')
          @text.byteindex(AT_SEPARATOR, stop) ? true : false
        end
        WORD_STOP = CredentialRule.regex('[' + SPACE + '\[({\])},;&\\\\<|"`\']')
        ESCAPED_END = /\A\\[nrt"'\\]/n
        # The end of an unquoted value: a blank, a delimiter before another pair, an unbalanced closer, an escaped line break or
        # quote.
        def word_end(position, limit)
          start = position
          limit = reach(position, limit)
          position += MARK_SIZE while at?(position, MARK)
          depth = 0
          while position < limit
            position = next_stop(position)
            break position = limit if position >= limit
            code = @text.getbyte(position)
            following = position + 1 < limit ? @text.getbyte(position + 1) : nil
            break if SPACES[code]
            case code
            when 40, 91, 123 then depth += 1
            when 41, 93, 125
              break if depth.zero?
              depth -= 1
            when 44, 59, 38 # , ; &
              break if following.nil? || SPACES[following] || pair_ahead?(position + 1)
              break if code == 38 && at?(position, '&quot;')
            when 92 then break if ESCAPED_END.match?(@text.byteslice(position, 2))
            when 60 then break if following == 47 || byte(position + 1) == 47
            when 124 then break if position + 1 >= @size || byte(position + 1) == 32
            when 34, 96 then break
            when 39 then break if following.nil? || !ALNUM[following]
            end
            position += 1
          end
          used(start, position)
          without_marks(start, position)
        end
        # A comma or a semicolon at the end belongs to the text around a value.
        def without_marks(start, stop)
          stop -= 1 while stop > start && ((code = @text.getbyte(stop - 1)) == 44 || code == 59)
          stop
        end
        # The next character a word may end at. The places between a position and it have the same one.
        def next_stop(position)
          return @stop if @stop_from && @stop_from <= position && position <= @stop
          @stop_from = position
          @stop = @text.index(WORD_STOP, position) || @size
        end
        CLOSED = %r{\G(?:[\r\n,;)\]\}(|&<>"'`#]|//|\\[nr"]|--)}n
        # Nothing of a sentence follows: the end of the line, punctuation of a list, a comment, a flag or another pair.
        def closed?(position)
          after = all_blanks(position)
          return true if after >= @size || @text.byteindex(CLOSED, after)
          return true if byte(after) == 46 && (after + 1 >= @size || space?(after + 1))
          after > position && (byte(after) == 45 || pair_ahead?(after))
        end
        # The double or single quote that is open at a position on its line. An apostrophe or an inch mark after a letter or a
        # digit opens nothing.
        def open_quote(position)
          read_quotes unless @quote_places
          index = (@quote_places.bsearch_index { |place| place >= position } || @quote_places.length) - 1
          index.negative? ? '' : @quotes[index]
        end
        def read_quotes
          @quote_places = []
          @quotes = []
          open = ''
          position = 0
          while (position = @text.index(/["'\\\r\n]/n, position))
            code = @text.getbyte(position)
            if code == 92
              position += [10, 13].include?(byte(position + 1)) ? 1 : 2
              next
            end
            now = if [10, 13].include?(code) then ''
                  elsif open == code.chr then ''
                  elsif open.empty? && !(position.positive? && alnum?(position - 1)) then code.chr
                  else open
                  end
            unless now == open
              open = now
              @quote_places << position
              @quotes << open
            end
            position += 1
          end
        end
        # The bracket that is open at a position on its line.
        def open_bracket(position)
          read_brackets unless @bracket_places
          index = (@bracket_places.bsearch_index { |place| place >= position } || @bracket_places.length) - 1
          index.negative? ? '' : @brackets[index]
        end
        def read_brackets
          @bracket_places = []
          @brackets = []
          open = []
          position = 0
          while (position = @text.index(/[\[\](){}\r\n]/n, position))
            code = @text.getbyte(position)
            if [10, 13].include?(code) then open.clear
            elsif [40, 91, 123].include?(code) then open << code.chr
            else open.pop
            end
            @bracket_places << position
            @brackets << (open.last || '')
            position += 1
          end
        end

        # ---- URLs ----
        URL_CHAR = '[^' + SPACE + '"<>\\\\]'
        URL_PART = '(?:<redacted>|<omitted: [^<>]{1,60}>|' + URL_CHAR + ')'
        URL_START = '(?:https?://|(?<![^' + SPACE + '])[/?])'
        URL = CredentialRule.regex(URL_START + URL_PART + '+', I)
        URL_HERE = CredentialRule.regex('\G' + URL_START + URL_PART, I)
        ANY_PART = '(?:<redacted>|[^' + SPACE + '"<>\\\\\'`])+'
        HOST_URL = CredentialRule.regex('(?<![A-Za-z0-9/_.@-])(?:[a-z0-9-]+\.)+[a-z]{2,12}(?::[0-9]{1,5})?/[^' + SPACE + '"<>\\\\\'`]+', I)
        HOST_HINT = %r{\.[a-z]{2,12}(?::[0-9]{1,5})?/}in
        SCHEME_URL = CredentialRule.regex('\G://' + ANY_PART)
        def urls = @urls ||= matches(URL)
        def matches(pattern)
          found = []
          position = 0
          while @text.byteindex(pattern, position)
            start, position = $~.byteoffset(0)
            found << [start, position]
          end
          found
        end
        # Every scheme:// as [start of the scheme, end of "://"], left to right.
        def schemes
          @schemes ||= begin
            found = []
            done = position = 0
            while (position = @text.index('://', position))
              start = position
              start -= 1 while start > done && (code = @text.getbyte(start - 1)) && (ALNUM[code] || [43, 45, 46].include?(code))
              start += 1 while start < position && !LETTER[@text.getbyte(start)]
              position += 3
              next unless start < position - 3
              found << [start, position]
              done = position
            end
            found
          end
        end
        # URLs of other schemes, and host.tld/path without one.
        def other_urls
          @other_urls ||= begin
            found = []
            done = 0
            hosts = HOST_HINT.match?(@text) ? matches(HOST_URL) : []
            with_scheme = schemes.filter_map do |start, stop|
              [start, $~.byteoffset(0)[1]] if start >= done && @text.byteindex(SCHEME_URL, stop - 3) && (done = $~.byteoffset(0)[1])
            end
            done = 0
            (with_scheme + hosts).sort.each do |start, stop|
              next if start < done
              found << [start, stop]
              done = stop
            end
            found
          end
        end
        def inside_url(position) = span_at(urls, position) || span_at(other_urls, position)
        def span_at(spans, position)
          return if spans.empty?
          index = (spans.bsearch_index { |start, _| start > position } || spans.length) - 1
          spans[index] if index >= 0 && position < spans[index][1]
        end
        def unquote(value)
          return value unless value.include?('%')
          CredentialRule.narrow_escapes(value)
        end
        # The query values of one URL. A name of the catalog hides any value; for a new name the value decides.
        def url_edits(start, stop)
          url = slice(start, stop)
          url = url.byteslice(0, url.index('#') || url.bytesize)
          mark = url.index('?')
          return [] unless mark
          pairs = []
          at = start + mark + 1
          url.byteslice(mark + 1, url.bytesize).split('&', -1).each do |pair|
            name, equals, value = pair.partition('=')
            pairs << [at + name.bytesize + 1, at + pair.bytesize, unquote(name.tr('+', ' ')), value] unless equals.empty? || value == MARK
            at += pair.bytesize + 1
          end
          user = nil
          pairs.filter_map do |from, to, name, value|
            next [from, to, MARK] if SIGNED[R.fold(name)] || R.published?(name)
            next if value.empty? || !R.new_name?(name)
            kind = R.kind(name)
            user = pairs.any? { |_, _, other, given| USER_NAMES[R.fold(other)] && !given.empty? } if user.nil?
            kind = R.as_kind(kind, 'C') if kind.last == 'pass' && user
            [from, to, MARK] if R.quoted_value?(unquote(value.tr('+', ' ')), kind)
          end
        end
        INFO_STOP = CredentialRule.regex('[' + SPACE + '/?#"<>\\\\]')
        ADDRESS_STOP = CredentialRule.regex('[' + SPACE + '"\'<>\\\\`]')
        PORT = /\A(?:[0-9]{1,5}|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\{[A-Za-z_][A-Za-z0-9_]*\}|PORT|<[a-z_]+>)\z/n
        IMAGE_TAG = /\A(?:sha256:|v[0-9]|[0-9]+[.][0-9]+[.][0-9]+(?![.0-9]))/n # docker://alpine:3.20@sha256:...
        USER_NOUNS = NOUNS.merge(CredentialRule.word_table('username name benutzer usuario')).freeze
        PASSWORD_NOUNS = NOUNS.merge(PASSWORD_WORDS).freeze
        VARIABLE = /\A(?:\$\{?[A-Za-z_]+\}?|\{[A-Za-z_]+\}|<[a-z_]+>)\z/n
        # The user information of scheme://info@host. It runs to the last @ before a slash, a question mark or a blank.
        def user_info_edits
          schemes.filter_map do |scheme, start|
            stop = start
            loop do
              stop = @text.index(INFO_STOP, stop) || @size
              break unless at?(stop, MARK)
              stop += MARK_SIZE
            end
            at = slice(start, stop).rindex('@')
            at += start if at
            at ||= at_after_path(start, stop)
            next unless at && at > start
            info = slice(start, at)
            next if info == MARK || info.end_with?(':' + MARK)
            colon = info.index(':')
            unless colon
              next [start, at, MARK] if R.token?(info) || UUID.match?(info)
              next
            end
            harmless = if slice(scheme, start).match?(%r{https?://\z}in)
                         VARIABLE.match?(info.byteslice(colon + 1, info.bytesize)) && !@text.byteindex(URL_HERE, scheme)
                       else
                         harmless_info?(info, colon, at)
                       end
            [start, at, MARK] unless harmless
          end
        end
        # A slash inside a password: the @ later in the word counts only when no port stands after the colon.
        def at_after_path(start, stop)
          colon = slice(start, stop).index(':')
          return if colon.nil? || byte(start) == 91 || ![47, 63, 35].include?(byte(stop)) || PORT.match?(slice(start + colon + 1, stop))
          if @address_stop.nil? || stop < @address_from || stop > @address_stop
            @address_from = stop
            @address_stop = @text.index(ADDRESS_STOP, stop) || @size
            @address_at = @text.rindex('@', @address_stop - 1)
          end
          @address_at if @address_at && @address_at >= stop && @address_at < @address_stop
        end
        def harmless_info?(info, colon, at)
          user = info.byteslice(0, colon)
          word = info.byteslice(colon + 1, info.bytesize)
          return true if word.empty? && !R.token?(user) && !UUID.match?(user)
          return true if IMAGE_TAG.match?(slice(at + 1, [at + 24, @size].min))
          return false if word.empty?
          folded = R.lower(word)
          R.placeholder?(word, FIXED) || (R.placeholder?(user, NO_WORDS) && NOUNS[folded]) || (PASSWORD_NOUNS[folded] && USER_NOUNS[R.lower(user)])
        end

        # ---- What stands before a pair ----
        USER_BEFORE = CredentialRule.regex('(?:\A|[^A-Za-z0-9])(?:user|user[ _-]?name|usr|uid|login|e-?mail|user[ _-]?id)["\'`*]{0,3}[ \t]*(?:=>|[:=])[* \t]*["\'`]?[^' + SPACE +
                                           ',;&"\'`(){}=]{1,80}["\'`]?[ \t]*(?:[,;&/]|and|or)?[ \t]*(?:\r?\n)?[ \t]*(?:- )?["\'`*:]{0,2}\Z', I)
        PASS_BEFORE = CredentialRule.regex('(?:pass|password|passcode|pwd)["\']?[ \t]*(?:=>|[:=])[ \t]*["\']?[^' + SPACE + ',;&"\'{}()=]{1,80}["\']?[ \t]*[,;&]?[ \t]*["\':]{0,2}\Z', I)
        LOOK_BACK = 160
        def before(position) = slice([position - LOOK_BACK, 0].max, position)
        def user_before?(position) = USER_BEFORE.match?(before(position))
        def pass_before?(position) = PASS_BEFORE.match?(before(position))
        # What stands before a position on its line, without the blanks around it; its last part when that is long.
        def line_before(position)
          start = line_start(position)
          start = (@line_first ||= all_blanks(start))
          return '' if start >= position
          part = R.rstrip(slice([start, position - 64].max, position), " \t")
          position - start > 64 ? 'x' + part : part
        end
        # Whether a question mark stands before a position on its line.
        def question_before?(position)
          @questions ||= matches(/\?/n)
          index = (@questions.bsearch_index { |place, _| place >= position } || @questions.length) - 1
          index >= 0 && @questions[index][0] >= line_start(position)
        end
        ENV_SHORT = /\A[ \t]*(?:- )?["']?\z/n
        ENV_WORD = /(?:\A|[ \t"'])(?:-e|--env|export|set|ENV|ARG|environment:)[ \t]+["']?\z/n
        ENV_START = /\G[ \t]*(?:\$ |> )?(?:env[ \t]+)?/n
        ENV_PAIRS = /\A(?:[A-Z_][A-Z0-9_]*=[^ \t]*[ \t]+)*/n
        ENV_LOOK = 4096
        # Whether a pair at a position is a setting: first on its line, or after export, set, -e, env, ";" or other X=y words.
        def env_line?(position)
          start = line_start(position)
          return true if position == start || byte(position - 1) == 59
          tail = slice([start, position - NAME_LIMIT].max, position)
          tail = 'x' + tail if position - NAME_LIMIT > start
          return true if ENV_SHORT.match?(tail) || ENV_WORD.match?(tail)
          unless @env_line == start
            @env_line = start
            @env_stop = @text.byteindex(ENV_START, start) ? $~.byteoffset(0)[1] : start
            @env_done = false
          end
          # The pairs up to here; the next question on this line goes on from there. A word that is no pair ends them for good.
          return false if @env_done || @env_stop > position || position - @env_stop > ENV_LOOK
          tail = slice(@env_stop, position)
          read = tail[ENV_PAIRS].bytesize
          @env_stop += read
          return true if read == tail.bytesize
          @env_done = tail.byteslice(read, tail.bytesize).match?(/[ \t]/n)
          false
        end
        COMMANDS = CredentialRule.words('commands')
        SETTING_STOP = /[,;& \t\r\n)\]}"'`<\\]/n
        ESCAPED_STOP = /\A\\[nr"]/n
        # The value of a setting may hold blanks. It runs to the next pair, a delimiter before one, a comment or the end of the
        # line; when the rest is a command or a sentence it ends at its first word.
        def setting_end(start, stop, limit, upper)
          position = start
          while position < limit
            position = @text.index(SETTING_STOP, position) || limit
            break position = limit if position >= limit
            code = @text.getbyte(position)
            case code
            when 44, 59, 38
              break if position + 1 >= limit || pair_ahead?(position + 1) || at?(position, '&quot;')
            when 32, 9
              break if blank?(position + 1) || byte(position + 1) == 35 || pair_ahead?(position + 1)
            when 92 then break if ESCAPED_STOP.match?(@text.byteslice(position, 2))
            else break unless upper && position < stop
            end
            position += 1
          end
          position -= 1 while position > start && blank?(position - 1)
          return stop if position < stop
          rest = slice(stop, position)
          return stop if rest.match?(%r{ [-/]|\||&&|>|, }n)
          words = rest.scan(WORD)
          return position if words.empty?
          return stop if COMMANDS[R.lower(words.first)] || words.any? { |word| SENTENCE[R.strip(R.lower(word), '.,')] } || rest.end_with?('.', '?')
          position
        end
        UPPER_STOP = CredentialRule.regex('[' + SPACE + ',;&\\\\<]')
        UPPER_ESCAPE = /\A(?:\\[nr"']|&quot;|<\/)/n
        # DB_PASSWORD=ab)c"d : in a settings line only a blank, an escape or a closing tag ends the word.
        def upper_end(start, limit)
          position = start
          while position < limit
            position = @text.index(UPPER_STOP, position) || limit
            break position = limit if position >= limit
            break if space?(position) || UPPER_ESCAPE.match?(@text.byteslice(position, 6)) || ([44, 59, 38].include?(@text.getbyte(position)) && pair_ahead?(position + 1))
            position += 1
          end
          without_marks(start, position)
        end
        LOWER_WORDS = CredentialRule.regex('\A[' + WORD_SPACE + ']*(?:[a-z]+(?:[' + WORD_SPACE + ']+|\z))*\z')
        def lower_words?(value) = LOWER_WORDS.match?(value) && value.scan(WORD).none? { |word| SENTENCE[word] }
        PAIR_LINE = /\A[ \t]*(?:- )?["']?[A-Za-z_][A-Za-z0-9_.-]*["']?[ \t]*:(?:[ \t]+[^ \t\n][^\n]*)?\z/n
        SECTION = /(?:\A|\n)[ \t]*\[[A-Za-z0-9_. :"-]+\][ \t]*\r?\n/n
        # The pair stands alone on its line in a YAML block, or under a [section] line.
        def settings_block?(position, limit, separator)
          start = line_start(position)
          return false unless ['', '-'].include?(line_before(position))
          if separator == '='
            @section = (@text.byteindex(SECTION) ? $~.byteoffset(0)[1] : @size + 1) unless @section
            return @section <= start
          end
          separator == ':' && [line_above(start), line_below(limit)].any? { |line| line && PAIR_LINE.match?(line.sub(/\r+\z/n, '')) }
        end
        NOT_WORD_SPACE = CredentialRule.regex('[^' + WORD_SPACE + ']')
        def line_above(start)
          stop = start
          while stop.positive?
            from = (@text.rindex("\n", stop - 1) || -1) + 1
            line = slice(from, stop)
            return line if NOT_WORD_SPACE.match?(line)
            stop = from - 1
          end
          nil
        end
        def line_below(limit)
          first = @text.index(NOT_WORD_SPACE, limit)
          return unless first
          from = [first.zero? ? 0 : (@text.rindex("\n", first - 1) || -1) + 1, limit].max
          slice(from, @text.index("\n", first) || @size)
        end

        # ---- Authorization and cookies ----
        SCHEMES = CredentialRule.words('schemes')
        STANDARD = /\A(?:[A-Z]{2,6}[ -]?[0-9.]+|(?:[Oo]?[Aa]uth|SAML|saml|HTTP|http|[Rr]bac|RBAC|[Ll]evel|[Aa]rgon)[0-9](?:[.][0-9])?)\z/n
        SCHEME_WORD = /\G[A-Za-z][A-Za-z0-9-]*/n
        CURL_HEADER = /(?:-H|--header)[ \t]*["']\Z/n
        PARAMETER = /\A[A-Za-z][A-Za-z0-9_-]*=/n
        LONG_PARAMETER = /=["']?[^ "',]{6,}/n
        def curl_header?(position) = CURL_HEADER.match?(slice([position - 24, 0].max, position))
        def authorization_edits(start, limit, quoted, tight, header, curl = false)
          limit = reach(start, limit)
          @text.byteindex(SCHEME_WORD, start)
          word_stop = $~ ? [$~.byteoffset(0)[1], limit].min : start
          unless word_stop > start && word_stop < limit && blank?(word_stop)
            stop = quoted ? limit : word_end(start, limit)
            value = slice(start, stop)
            return [] if value.empty? || R.placeholder?(value, PLAIN) || R.reference?(value, slice(start, [limit, stop + 64].min), 'authorization') || R.path?(value)
            return [[start, stop, MARK]] if (quoted && !value.include?(' ')) || tight || (curl && stop >= limit)
            sure = R.token?(value) || (header && closed?(stop) && byte(stop) != 44 && R.mixed?(value) && value.bytesize >= 8 && !STANDARD.match?(value))
            return sure ? [[start, stop, MARK]] : []
          end
          scheme = R.lower(slice(start, word_stop))
          from = all_blanks(word_stop)
          stop = word_end(from, limit)
          word = slice(from, stop)
          return [] if word.empty? || word.start_with?('<', '[', '{', '(', '${') || R.placeholder?(word, PLAIN) || R.reference?(word, slice(from, [limit, stop + 64].min), '')
          after = all_blanks(stop)
          alone = after >= limit || [44, 59].include?(byte(stop))
          return alone || quoted || R.mixed?(word) ? [[start, stop, MARK]] : [] if %w[bearer basic].include?(scheme)
          known = SCHEMES[scheme]
          if (known || header) && PARAMETER.match?(word) && LONG_PARAMETER.match?(slice(from, used(from, limit)))
            sure = (known && scheme != 'token') || !alone || R.mixed?(R.strip(word.split('=', 2)[1], '"\''))
            return sure ? [[start, limit, MARK]] : []
          end
          if known
            sure = (R.mixed?(word) && !STANDARD.match?(word)) || (header && alone && word.match?(/\A.+:.+\z/mn)) || ((quoted || curl) && alone && !word.end_with?('.', '?'))
            return sure ? [[start, stop, MARK]] : []
          end
          sure = header && alone && ((R.mixed?(word) && word.bytesize >= 8 && !STANDARD.match?(word)) || ANY_UUID.match?(word))
          sure ? [[start, limit, MARK]] : []
        end
        COOKIE_PART = CredentialRule.regex('([!#$%&\'*+.^_`|~0-9A-Za-z-]+)=([^;' + SPACE + ']+)')
        COOKIE_FIRST = CredentialRule.regex('\A[!#$%&\'*+.^_`|~0-9A-Za-z-]+=[^;' + SPACE + ']')
        COOKIE_ATTRIBUTES = CredentialRule.word_table('samesite path domain max-age expires version')
        COOKIE_IDS = CredentialRule.word_table('sid ssid jsessionid phpsessid connect.sid')
        # A cookie header is hidden whole when one of its parts holds a credential; Path=/ and theme=dark hold none.
        def cookie_edits(start, stop)
          value = slice(start, used(start, reach(start, stop)))
          bare = R.strip(value, " \t")
          if !COOKIE_FIRST.match?(bare) || bare.match?(%r{\A[A-Za-z0-9+/]{8,}={1,2}\z}n)
            return !bare.include?(' ') && (R.weak?(bare) || R.token?(bare)) ? [[start, start + bare.bytesize, MARK]] : []
          end
          value.scan(COOKIE_PART) do |name, given|
            folded = R.lower(name)
            next if COOKIE_ATTRIBUTES[folded]
            given = R.strip(given, "\"',")
            next if given == MARK || R.placeholder?(given, PLAIN)
            return [[start, stop, MARK]] if (R.token?(given) && !R.date_like?(given)) || R.weak?(given, true) || (COOKIE_IDS[folded] && given.bytesize > 3)
            kind = R.kind(name)
            next if kind.cls.empty? || given.bytesize <= 3
            return [[start, stop, MARK]] if R.mixed?(given) || %w[session token sid auth].include?(kind.last)
          end
          []
        end

        # ---- Values of clear names that are code, a list or on the next line ----
        WRAPPER = /\A(?:await +|new +)?(?:[A-Za-z_][A-Za-z0-9_]*(?:\.|::))*(?:SecretStr|SecretString|SecretBytes|Secret|Some|str|String|bytes|b64decode|new|from)\( *b?(["'])([^"'\r\n]+)\1/n
        DEFAULT = /(?: (?:or|\|\||\?\?) +|(?:getenv|get|env|fetch|getOrDefault|getProperty)\( *["'][^"'\r\n]+["'] *, *|\? *["'][^"'\r\n]*["'] *: *)(["'`])([^"'`\r\n]+)\1/n
        # password = os.getenv("X", "secret"), = a or "secret", = SecretStr("secret").
        def statement_edits(start, limit, kind)
          return [] if start >= limit
          code = slice(start, used(start, reach(start, limit)))
          return [] unless code.match?(/["'`]/n)
          found = []
          depth = read = position = 0
          while code.byteindex(DEFAULT, position)
            match = $~
            from, position = match.byteoffset(0)
            before = code.byteslice(read, from - read)
            depth += before.count('([{') - before.count(')]}')
            read = from
            found << match.byteoffset(2) if depth.zero? || !match[0].start_with?(' ', '?')
          end
          found << $~.byteoffset(2) if WRAPPER.match(code)
          found.filter_map { |from, to| [start + from, start + to, MARK] if default_value?(start + from, start + to, kind) }
        end
        # Several names of one line can lead to the same default: each is read once.
        def default_value?(start, stop, kind)
          judged = (@judged ||= {}.compare_by_identity)[kind] ||= {}
          judged.fetch(start) { judged[start] = R.quoted_value?(slice(start, stop), kind) }
        end
        # {Host:db Password:x} or map[a:b password:x]: tight pairs side by side.
        def tight_dump?(position, stop)
          return false unless ['[', '{'].include?(open_bracket(position))
          line = slice([line_start(position), position - LOOK_BACK].max, position)
          line.match?(/[A-Za-z_]:[^ \t:"']* +\Z/n) || slice(stop, [stop + 80, @size].min).match?(/\A +[A-Za-z_][A-Za-z0-9_]*:[^ \t]/n)
        end
        LIST_STRING = /(["'])([^"'\r\n]*)\1([ \t]*:)?/n
        SCHEMA_WORD = /["']?(?:type|description|minLength|required|valueFrom)["']?[ \t]*:/n
        ONLY_STRINGS = /\A\([ \t\r\n]*b?(["'])[^"'\r\n]*\1(?:[ \t\r\n]*,[ \t\r\n]*b?(["'])[^"'\r\n]*\2)*[ \t\r\n,]*\)\z/n
        # The value begins with a bracket: it is hidden up to the closing one when a word in it is a credential.
        def bracket_edits(start, kind, quote, tight)
          stop = used(start, member_end(start, reach(start, @size)))
          return [] unless [41, 93, 125].include?(byte(stop - 1))
          value = slice(start, stop)
          return [] if SCHEMA_WORD.match?(value) || (value.start_with?('(') && !ONLY_STRINGS.match?(value)) # a schema, an expression
          strings = []
          value.scan(LIST_STRING) { |_, string, name| strings << string unless name }
          hidden = strings.any? { |string| string.bytesize > 1 && R.quoted_value?(string, kind) && (kind.cls != 'C' || !string.include?(' ')) }
          if strings.empty?
            return [] if value.start_with?('(')
            words = value.split(/[\]\[(){},; \t\r\n]+/n).reject(&:empty?)
            hidden = if kind.cls == 'C'
                       words.any? { |word| R.mixed?(word) && !R.reference?(word, word, '') } ||
                         (tight && words.length == 1 && !PLAIN[words.first] && words.first.match?(/\A[a-z]+\z/n) && value.start_with?('['))
                     else
                       words.any? { |word| R.weak?(word) }
                     end
          end
          hidden ? [[start, stop, quote + MARK + quote]] : []
        end
        def next_line(position) = position + (at?(position, "\r\n") ? 2 : 1)
        NEXT_LINES = 40
        # Nothing stands after the name: one word or one value in quotes on the next line, or a list of words.
        def next_value_edits(limit, kind)
          lines = []
          full = []
          at = limit
          while at < @size && lines.length < NEXT_LINES
            at = next_line(at)
            stop = line_end([at, @size].min)
            from = all_blanks(at)
            lines << [from, stop]
            full << lines.last if from < stop && !at?(from, '```')
            break if full.length == 1 && lines.length < 4 && !at?(full.first[0], '- ') # one value is near: no more is needed
            at = stop
          end
          return [] if full.empty? || (lines.length - full.length > 3 && lines.first(3).all? { |from, to| from >= to })
          from, to = full.first
          return list_edits(full) if at?(from, '- ')
          quote = quote_at(from)
          if ['"', "'"].include?(quote)
            stop = close_of(quote, from + 1, to)
            return stop && blanks(stop + 1) >= to - 1 && R.quoted_value?(slice(from + 1, stop), kind) ? [[from + 1, stop, MARK]] : []
          end
          value = R.rstrip(slice(from, to), " \t")
          sure = !value.include?(' ') && R.mixed?(value) && !R.placeholder?(value, PLAIN) && !R.reference?(value, value, kind.name) && !R.date_like?(value)
          sure ? [[from, from + value.bytesize, MARK]] : []
        end
        def list_edits(lines)
          lines.take_while { |from, _| at?(from, '- ') }.filter_map do |from, to|
            from = blanks(from + 1)
            item = R.rstrip(slice(from, to), " \t")
            value = R.strip(item, '"\'')
            next if value.include?(' ') || !R.mixed?(value)
            from += item.index(value)
            [from, from + value.bytesize, MARK]
          end
        end
        # YAML | and >: the deeper lines after it.
        def block_edits(limit, position)
          start = line_start(position)
          own = blanks(start) - start
          at = limit
          spans = []
          while at < @size
            at = next_line(at)
            stop = line_end([at, @size].min)
            from = all_blanks(at)
            if from < stop
              break if from - at <= own
              spans << [from, stop]
            end
            at = stop
          end
          value = spans.map { |from, to| slice(from, to) }.join(' ')
          value.empty? || R.label?(value) || R.placeholder?(value, PLAIN) ? [] : spans.map { |from, to| [from, to, MARK] }
        end

        # ---- Pairs: name=value, name: value, "name": value ----
        # [quote, end of the name, bracket] for "name", x["name"] and [name] =>
        def quoted_name(stop, separator)
          if byte(stop - 1) == 93
            quote = quote_before(stop - 1)
            return [quote, stop - 2, '"'] if ['"', "'"].include?(quote)
            return ['', stop - 1, '['] if separator == '=>'
          end
          quote = quote_before(stop)
          [quote, stop - quote.bytesize, '']
        end
        NO_PAIR_AFTER = TABLES['<>~+*/|^:\-'] # <= >= += and the like
        AFTER_TILDE = [nil, 32, 9, 47, 34, 39].freeze # =~ in a condition; =~/folder is a value
        KEY_LIKE = CredentialRule.word_table('key apikey token')
        FIRST_OF_TWO = /([A-Za-z]{2,12}) \Z/n
        SECOND_OF_TWO = TWO_WORDS.keys.flat_map { |word| (2...word.bytesize).map { |at| word.byteslice(at, word.bytesize) } }.flat_map { |part| [part, part + 's'] }.to_h { |part| [part, true] }.freeze
        TYPE_AFTER = /\A[ \t]*[^=:"'\r\n]{1,60}\z/n # what stands between "name:" and "="
        TYPE_TAG = /\G(?:(?:!![a-z]+|&[A-Za-z_][A-Za-z0-9_]*)[ \t]+(?=[^ \t\r\n])|string\([0-9]+\) +(?="))/n # !!str x, &anchor x, string(9) "x"
        STRING_PREFIX = /\G(?:[bfruBFRUL]{1,2}|[@$]{1,2})(?=["'])/n
        PREFIXES = TABLES['bfruBFRUL@$']
        CLOSES_TEXT = [nil, 32, 9, 13, 10, 41, 44, 59, 93, 125, 46, 58, 43, 62, 124].freeze
        Pair = Struct.new(:start, :name_stop, :name, :kind, :separator, :quote, :bracket, :dash)
        def pair_edits
          found = []
          done = position = 0
          while @text.byteindex(SEPARATOR, position)
            from, position = $~.byteoffset(0)
            next if from < done
            hit, read = pair_at(from, position, $~[0])
            next unless hit
            hit = full_length(hit) unless @work.positive?
            found.concat(hit)
            hit.each { |edit| done = edit[1] if edit[1] > done } unless read
            done = read if read && read > done
          end
          found
        end
        # The edits of the pair at a separator and, when it has none, how far the text is read already; nil when no pair stands
        # here.
        def pair_at(from, after, separator)
          return if from.zero?
          before = @text.getbyte(from - 1)
          if separator == ':'
            following = @text.getbyte(after)
            return if following == 58 || before == 58 || (following == 47 && @text.getbyte(after + 1) == 47)
          else
            return if before == 96
            return if separator == '=' && (NO_PAIR_AFTER[before] || (@text.getbyte(after) == 126 && AFTER_TILDE.include?(@text.getbyte(after + 1))))
          end
          name_stop = blanks_back(from - 1) + 1
          gap = from - name_stop
          stars = 0
          while name_stop.positive? && stars < 3 && byte(name_stop - 1) == 42 # **password**: x
            name_stop -= 1
            stars += 1
          end
          quote = bracket = ''
          code = byte(name_stop - 1)
          quote, name_stop, bracket = quoted_name(name_stop, separator) if code == 34 || code == 39 || code == 93 || code == 96
          chars = bracket.empty? ? NAMES : PLAIN_NAMES
          start = name_stop
          first = name_stop > NAME_LIMIT ? name_stop - NAME_LIMIT : 0
          start -= 1 while start > first && chars[@text.getbyte(start - 1)]
          return if start == name_stop && separator != '='
          name = @text.byteslice(start, name_stop - start)
          if (open = name.rindex('[')) && !name.index(']', open) # map[password:x
            start += open + 1
            name = slice(start, name_stop)
          end
          kind = R.kind(name)
          name_start = start
          start, kind = two_words(start, name, kind) if start.positive? && @text.getbyte(start - 1) == 32 && !name.empty?
          return if !quote.empty? && !at?(start - quote.bytesize, quote) && !at?(name_start - quote.bytesize, quote)
          typed = separator == '=' && quote.empty? ? typed_kind(name_start, from, kind) : nil # password: String = "x"
          kind = typed if typed
          return if kind.cls.empty?
          return if separator == ':' && !quote.empty? && gap.positive? && question_before?(start) # a ? "SECRET_KEY" : "API_KEY"
          return if separator == ':' && quote.empty? && start.positive? && byte(start - 1) == 58 && !blank?(after) && after < @size # user:password:generate
          if (kind.last == 'pass' && kind.cls == 'A') || kind.cls == 'P'
            place = start - quote.bytesize
            kind = R.beside_user(kind) if user_before?(place) || (kind.cls == 'P' && pass_before?(place))
          end
          dash = start > 1 && byte(start - 1) == 47 && blank?(start - 2) && separator == ':' # /password:x
          kind = R.as_kind(kind, 'C') if dash && kind.last == 'pass'
          value_edits(Pair.new(start, name_stop, name, kind, separator, quote, bracket, dash), after, gap, typed)
        end
        # API key: x and client secret: x are one clear name; cache key: x is ambiguous.
        def two_words(start, name, kind)
          return [start, kind] if kind.cls.empty? && !SECOND_OF_TWO[R.fold(name)]
          first = FIRST_OF_TWO.match(slice([start - 13, 0].max, start))
          return [start, kind] unless first
          before = start - first[0].bytesize
          return [start, kind] if before.positive? && (alnum?(before - 1) || byte(before - 1) == 95)
          word = R.lower(first[1])
          both = R.fold(first[1] + name)
          if TWO_WORDS[both] || (both.end_with?('s') && TWO_WORDS[both.chop]) then [before, R.kind(first[1] + '_' + name)]
          elsif kind.cls == 'P' && PIN_OWNER[word] then [start, Kind.new('P', 'pin', false, false, true, name)]
          elsif kind.last == 'key' && (NOT_KEY[word] || word == 'public') then [start, Kind.new('A', 'key', false, false, true, name)]
          elsif kind.cls == 'S' && NOT_TOKEN[word] then [start, Kind.new('A', kind.last, false, false, false, name)]
          else [start, kind]
          end
        end
        def typed_kind(start, separator, kind)
          return unless kind.cls.empty? || kind.cls == 'A'
          first = line_start(start)
          return if first == start
          line = slice([first, start - 200].max, separator)
          colon = line.rindex(':')
          return unless colon && TYPE_AFTER.match?(line.byteslice(colon + 1, line.bytesize))
          stop = colon
          stop -= 1 while stop.positive? && ((code = line.getbyte(stop - 1)) == 32 || code == 9)
          stop -= 1 if stop.positive? && line.getbyte(stop - 1) == 63
          first = stop
          first -= 1 while first.positive? && stop - first < NAME_LIMIT && PLAIN_NAMES[line.getbyte(first - 1)]
          first += 1 while first < stop && !(LETTER[code = line.getbyte(first)] || code == 95)
          return if first == stop
          found = R.kind(line.byteslice(first, stop - first))
          found if found.cls == 'C' || found.cls == 'P'
        end
        def value_edits(pair, after, gap, typed)
          kind = pair.kind
          separator = pair.separator
          value = after
          value += 1 while value - after < 3 && ((code = @text.getbyte(value)) == 42 || code == 95) # **Password:** x
          value = blanks(value > after && blank?(value) ? value : after)
          joined = false
          first = @text.getbyte(value)
          if first == 92 && (code = @text.getbyte(value + 1)) && (code == 13 || code == 10) # the line goes on
            joined = value == after
            value = blanks(line_end(value) + (at?(value + 1, "\r\n") ? 2 : 1))
            first = @text.getbyte(value)
          end
          if (first == 33 || first == 38 || first == 115) && separator != '=' && separator != ':=' && @text.byteindex(TYPE_TAG, value) # ! & s
            value = $~.byteoffset(0)[1]
            first = @text.getbyte(value)
          end
          url = inside_url(after)
          limit = line_end(value > @size ? @size : value)
          tight = (separator == '=' || pair.dash) && (value == after || joined) && gap.zero?
          limit = [limit, url[1]].min if url
          open = pair.quote.empty? ? open_quote(pair.start) : ''
          quote = ''
          unless url || first.nil?
            quote = quote_at(value)
            if quote.empty? && PREFIXES[first] && @text.byteindex(STRING_PREFIX, value)
              value = $~.byteoffset(0)[1]
              quote = quote_at(value)
            end
          end
          return if !quote.empty? && quote == open && CLOSES_TEXT.include?(byte(value + 1)) # it closes the text the name stands in
          if first == 60 && at?(value, MARK)
            stop = word_end(value, limit)
            # Text right after a marker is a rest of the value.
            return [alnum?(value + MARK_SIZE) && value + MARK_SIZE < stop ? [[value, stop, MARK]] : [], value + MARK_SIZE]
          end
          if first == 60 && quote.empty? && ((code = @text.getbyte(value + 1)) == 47 || code == 33 || code == 37 || letter?(value + 1)) # a tag or <your key>
            return unless kind.cls == 'C'
            line = slice(value, used(value, reach(value, limit)))
            inner = line.byteslice(1, (line.index('>') || return) - 1)
            return if !R.mixed?(inner) || !R.kind(inner).cls.empty? || inner.include?(' ')
          end
          return in_quotes(pair, value, quote, limit) unless quote.empty?
          return [statement_edits(value, limit, kind)] if typed
          return [[]] if separator.start_with?('==', '!=')
          return if kind.cls == 'H' && url
          return header_edits(pair, value, limit, open, tight, url) if kind.cls == 'H' || kind.cls == 'K'
          hit = bare_edits(pair, value, limit, tight, url, open)
          hit = statement_edits(value, line_end(value), kind) if hit.empty? && kind.cls == 'C' && !url
          [hit]
        end
        NEXT_STRING = /\G[ +]*? *[+.]? *(["'])([^"'\r\n]{4,})\1/n
        def in_quotes(pair, value, quote, limit)
          kind = pair.kind
          start = value + quote.bytesize
          stop = close_of(quote, start, reach(start, @size)) || word_end(start, limit)
          given = slice(start, stop)
          return [[], stop] if given == MARK
          return [[[start, stop, MARK]]] if given.start_with?(MARK) && alnum?(start + MARK_SIZE)
          return [authorization_edits(start, stop, true, false, true)] if kind.cls == 'H'
          return [cookie_edits(start, stop)] if kind.cls == 'K'
          return [[]] if given.empty?
          return [%w[C P].include?(kind.cls) ? statement_edits(value, line_end(stop), kind) : []] unless R.quoted_value?(given, kind)
          after = stop + quote.bytesize
          hit = [[start, stop, MARK]]
          if kind.cls == 'C' && at?(stop, quote) && (alnum?(after) || [34, 39, 92].include?(byte(after))) # 'a'b, 'a''b'
            after = [after, word_end(after, line_end([after, @size].min))].max
            rest = @text.index(REST_STOP, after) || @size
            hit = [[start, rest, MARK + quote]]
          end
          # "a" + "b"
          hit << [*$~.byteoffset(2), MARK] if @text.byteindex(NEXT_STRING, after) && $~[0].include?('+') && $~.byteoffset(0)[1] <= line_end(after)
          [hit]
        end
        REST_STOP = CredentialRule.regex('[' + SPACE + ',;)\]}]')
        HEADER_LINE = ['', '>', '<', '-', '--header', '-H'].freeze
        COOKIE_STOP = /[&#;]/n
        def header_edits(pair, value, limit, open, tight, url)
          close = open.empty? ? nil : closing(open, value, limit)
          if pair.kind.cls == 'H'
            line = line_before(pair.start)
            header = !open.empty? || HEADER_LINE.include?(line) || R.strip(line, '*`"\'- ').empty?
            hit = authorization_edits(value, close || limit, false, tight, header, curl_header?(pair.start))
            quote = pair.quote
            return [quote.empty? ? hit : hit.map { |start, stop, mark| [start, stop, quote + mark + quote] }]
          end
          if value >= limit && !url
            first = @text.index(NOT_SPACE, limit)
            return [first ? cookie_edits(first, line_end(first)) : []]
          end
          return [cookie_edits(value, close || limit)] unless tight || url
          stop = word_end(value, limit)
          stop = value + (slice(value, stop).index(COOKIE_STOP) || stop - value) if url
          given = slice(value, stop)
          [R.rstrip(given, '=').include?('=') || R.weak?(given, true) ? cookie_edits(value, stop) : []]
        end
        NOT_SPACE = CredentialRule.regex('[^' + SPACE + ']')

        # The end of a value in a URL: a slash ends it only in the path.
        def url_value_end(start, limit, url)
          line = slice(start, used(start, reach(start, limit)))
          @url_marks ||= {}
          mark = @url_marks[url[0]] ||= url[0] + (slice(*url).index(/[?#]/n) || @size)
          start + (line.index(mark < start ? /[&#;?]/n : %r{[&#;?/]}n) || line.bytesize)
        end
        BLOCK_MARKS = %w[| > |- >- |+ >+].freeze
        DEFAULT_HERE = /\G\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}\r\n]{4,})\}/n
        DOTTED = CredentialRule.regex('\A' + IDENTIFIER + '(?:\.' + IDENTIFIER + ')+\z')
        CALL = CredentialRule.regex('\A' + IDENTIFIER + '(?:\.' + IDENTIFIER + ')*(?:\(["\')A-Za-z]|\[["\'])')
        FOUR_GROUPS = /\G[a-z]{4}(?: [a-z]{4}){3}(?![A-Za-z0-9 ])/n # an app password
        # The value has no quotes.
        def bare_edits(pair, start, limit, tight, url, open)
          kind = pair.kind
          position = pair.start
          separator = pair.separator
          limit = closing(open, start, limit) || limit unless open.empty?
          stop = url ? url_value_end(start, limit, url) : word_end(start, limit)
          value = slice(start, stop)
          clear = kind.cls == 'C'
          if value.empty?
            return [] unless clear && (separator == ':' || separator == '=') && url.nil? && open.empty?
            line_stop = line_end([start, @size].min)
            return all_blanks(start) >= line_stop ? next_value_edits(line_stop, kind) : []
          end
          return block_edits(line_end(start), position) if clear && separator == ':' && BLOCK_MARKS.include?(value)
          after_semicolon = byte(position - 1) == 59
          if kind.clear_or_secret? && value.start_with?('[', '(', '{') && (url.nil? || after_semicolon)
            if after_semicolon && tight && clear && value.start_with?('{') && (close = slice(start, used(start, reach(start, limit))).index('}')) # Pwd={a;b}
              inner = slice(start + 1, start + close)
              return R.kind(inner).cls.empty? && !PLAIN[R.lower(inner)] ? [[start, start + close + 1, MARK]] : []
            end
            unless value.start_with?('{') && R.template?(value)
              found = bracket_edits(start, kind, separator == ':' ? pair.quote : '', tight)
              return found if !found.empty? || !IN_BRACKETS.match?(R.bare(value))
            end
          end
          stop = hidden_stop(pair, start, stop, url ? unquote(value) : value, limit, url, tight, open)
          return [] unless stop
          return [[start, stop, MARK]] unless separator == ':' && pair.bracket.empty? && !pair.quote.empty?
          [[start, stop, pair.quote + MARK + pair.quote]]
        end
        URL_NAMES = CredentialRule.word_table('session key pass signature sessionid cookie')
        X_HEADER = /\A[Xx]-/n

        # Where the value of a pair without quotes ends when it is hidden, else nil.
        def hidden_stop(pair, start, stop, raw, limit, url, tight, open)
          kind = pair.kind
          position = pair.start
          if kind.cls == 'P'
            return unless (R.pin_value?(raw, kind) && !slice(stop, [stop + 2, @size].min).match?(/\A[.,\/][0-9]/n)) || R.ambiguous_value?(raw, kind)
            return stop - (raw.end_with?('.', '!', '?') ? 1 : 0)
          end
          rest = slice(start, [limit, stop + 64].min)
          if !tight && kind.clear_or_secret? && X_HEADER.match?(pair.name) && all_blanks(stop) >= limit && (!open.empty? || ['', '>', '<', '-'].include?(line_before(position)))
            return R.placeholder?(raw, PLAIN) || R.reference?(raw, rest, pair.name) || R.digits?(raw) ? nil : stop # a header line with one word
          end
          env = tight && url.nil? && byte(stop) != 44 && env_line?(position) && (kind.upper || R.fold(raw) != R.fold(pair.name))
          capitals = env && kind.upper
          if kind.cls == 'S' && !(capitals && (kind.owner || kind.last == 'secret' || R.mixed?(raw)))
            return if R.placeholder?(raw, PLAIN) || raw.start_with?('$') || R.reference?(raw, rest, pair.name)
            return R.weak?(raw, true) ? stop : nil if tight
            return if kind.last == 'auth' && raw.count(':') == 1 && !raw.start_with?(':')
            return R.weak?(raw) && (closed?(stop) || R.token?(raw)) ? stop : nil
          end
          if kind.cls == 'A' && !(capitals && kind.last == 'credential')
            sure = R.ambiguous_value?(raw, kind) || (tight && kind.last == 'pass' && R.weak?(raw, true)) ||
                   (url && !kind.owner && URL_NAMES[kind.last] && !R.digits?(raw) && R.weak?(raw, true))
            return sure ? stop : nil
          end
          clear_stop(pair, start, stop, raw, limit, rest, env, tight, open)
        end

        # A clear name, or NAME_TOKEN=value in capitals in a settings line.
        def clear_stop(pair, start, stop, raw, limit, rest, env, tight, open)
          kind = pair.kind
          position = pair.start
          separator = pair.separator
          if byte(start) == 36 && @text.byteindex(DEFAULT_HERE, start) && $~.byteoffset(0)[1] <= limit # ${NAME:-value}
            default = $~[1]
            return $~.byteoffset(0)[1] if !PLAIN[R.lower(default)] && !default.start_with?('?', '+', '$') && !R.path?(default)
          end
          return if KEY_LIKE[kind.last] && KEY_DUMMY[R.lower(raw)]
          number = R.bare(raw)
          if !number.equal?(raw) && R.digits?(number)
            stop = start + number.bytesize
            raw = number
          end
          return if kind.last == 'pwd' && R.folder?(raw) && !(byte(position - 1) == 59 || user_before?(position))
          if R.digits?(raw)
            return if kind.plural || raw.bytesize < 4 || (kind.last == 'pass' && R.pass_number?(raw))
            return if raw.bytesize == 4 && !kind.name.empty? && separator == ':' && kind.last != 'passcode' && !closed?(stop)
            return tight || kind.last == 'passcode' || closed?(stop) ? stop : nil
          end
          return if R.date_like?(raw) || (kind.last != 'pwd' && R.path?(raw))
          if env
            return if CALL.match?(rest) || (!kind.upper && DOTTED.match?(raw) && ROOTS[raw.split('.').first])
            line = open.empty? ? line_before(position) : nil
            if line && (line.empty? || SETTING_BEFORE[line] || line.end_with?(';')) # the value of a settings line may hold blanks
              long = setting_end(start, stop, limit, kind.upper)
              return line.end_with?(';') || !R.label?(slice(start, long)) ? long : nil if long > stop
              line_stop = used(start, reach(start, limit))
              sentence = line_stop > stop && ((SENTENCE[R.strip(R.lower(raw), '.,')] && slice(stop, line_stop).match?(NOT_WORD_SPACE)) || R.label?(slice(start, line_stop)))
              return if (sentence || R.label?(raw)) && !R.mixed?(raw)
              if kind.upper
                stop = [upper_end(start, limit), stop].max
                raw = slice(start, stop)
              end
            end
          elsif R.reference?(raw, rest, pair.name) || (raw.match?(/\A[A-Za-z_][A-Za-z_.]*\z/n) && open_bracket(position) == '(' && !user_before?(position))
            return
          end
          return if raw.start_with?('(', '[', '{') && !IN_BRACKETS.match?(R.bare(raw))
          return loose_stop(pair, start, stop, raw, limit, open) unless tight
          return if byte(position - 1) == 45 && raw.match?(/\A[A-Z][A-Z_]+\z/n) # --password=PASS
          return if raw == '0' || raw == '1' || R.placeholder?(raw, env && kind.upper ? FIXED : PLAIN)
          stop if env || !R.names_a_secret?(raw)
        end
        SETTING_BEFORE = CredentialRule.word_table('export set -')
        # A clear name and a word after ": " or " = ", where a sentence may stand too.
        def loose_stop(pair, start, stop, raw, limit, open)
          kind = pair.kind
          position = pair.start
          separator = pair.separator
          return if R.placeholder?(raw, PLAIN) || raw.start_with?('http://', 'https://', '--', '!')
          return $~.byteoffset(0)[1] if raw.bytesize == 4 && kind.last == 'password' && @text.byteindex(FOUR_GROUPS, start) && lower_words?($~[0])
          if R.mixed?(raw) && !R.names_a_secret?(raw) && !(separator == ':' && STANDARD.match?(raw))
            return !kind.plural || R.token?(raw) || all_blanks(stop) >= limit ? stop : nil if closed?(stop)
            return R.token?(raw) || (!kind.plural && raw.match?(/\A[a-z].*[0-9!@#$%^&*]\z/mn) && raw.match?(/[0-9]/n)) ? stop : nil
          end
          word = R.bare(raw)
          return unless word.match?(/\A[a-z]+\z/n) && !SENTENCE[word]
          return stop if raw.bytesize >= 24
          return unless word.bytesize > 3
          if (separator == ':' || separator == '=') && open.empty? && settings_block?(position, limit, separator)
            line = R.rstrip(slice(start, limit), " \t")
            return start + line.bytesize if lower_words?(line)
          end
          return stop if (closed?(stop) || raw.end_with?('.', ',', ';')) && user_before?(position) && open_bracket(position) != '('
          return stop if separator == ':' && start == pair.name_stop + pair.quote.bytesize + 1 && tight_dump?(position, stop)
          stop if pair.bracket == '[' || (separator == '=>' && byte(position - 1) == 58) || pair.dash
        end

        # ---- Command line: --name value and -name value ----
        FLAG = /(?<![^ \t\r\n\v\f"'`(\[])(--?)([A-Za-z][A-Za-z0-9_.-]{0,127})(?:[ \t]+(?:\\\r?\n[ \t]*)?)(?=[^ \t\r\n])/n
        FLAG_WORDS = CredentialRule.words('flag_words')
        AFTER_WORDS = CredentialRule.words('after_words')
        PLAIN_OR_FLAG = PLAIN.merge(FLAG_WORDS).freeze
        COMMAND_LINE = %r{\A[ \t]*(?:[$>#%] )?(?:(?:sudo|env|time|nohup)[ \t]+)*(?:[A-Z_][A-Z0-9_]*=[^ \t]*[ \t]+)*[a-z./~][A-Za-z0-9_./~+-]*(?:[ \t]|\Z)}n
        COMMAND_WORDS = CredentialRule.word_table('run add pass in a at e')
        def command_before?(position)
          start = line_start(position)
          quote = open_quote(position)
          start = [start, (@text.rindex(quote, position - 1) || -1) + 1].max unless quote.empty?
          return false if reach(start, position) < position
          line = slice(start, used(start, position))
          COMMAND_LINE.match?(line) && line.scan(WORD).none? { |word| FLAG_WORDS[R.strip(R.lower(word), '.,:')] && !COMMAND_WORDS[word] }
        end
        def flag_edits
          found = []
          position = 0
          while @text.byteindex(FLAG, position)
            match = $~
            from, position = match.byteoffset(0)
            name = match[2]
            kind = R.kind(name)
            next if kind.cls.empty? || kind.cls == 'H' || (match[1] == '-' && !(kind.clear_or_secret? && name.bytesize > 3))
            found.concat(flag_value(from, position, name, kind))
          end
          found
        end
        def flag_value(from, start, name, kind)
          quote = quote_at(start)
          limit = line_end(start)
          return [] if (!quote.empty? && quote == open_quote(from)) || [45, 92].include?(byte(start))
          start += quote.bytesize
          stop = quote.empty? ? word_end(start, limit) : close_of(quote, start, limit) || limit
          value = slice(start, stop)
          return [] if value.empty? || value == MARK || [45, 92].include?(byte(start))
          return cookie_edits(start, stop) if kind.cls == 'K'
          sure = if kind.cls == 'P' then R.pin_value?(value, kind) || R.ambiguous_value?(value, kind)
                 elsif kind.cls == 'A' then R.ambiguous_value?(value, kind)
                 elsif !quote.empty? then R.quoted_value?(value, kind)
                 else flag_word?(from, start, stop, value, limit, name, kind)
                 end
          sure ? [[start, stop, MARK]] : []
        end
        def flag_word?(from, start, stop, value, limit, name, kind)
          return false if R.placeholder?(value, PLAIN_OR_FLAG) || value.match?(/\A[A-Z][A-Z_]*[.,;\]]*\z/n) || R.reference?(value, slice(start, [limit, stop + 64].min), name) ||
                          R.path?(value) || R.names_a_secret?(value) || R.date_like?(value)
          return R.weak?(value, true) if kind.cls == 'S'
          return true if R.mixed?(value)
          return false if value.bytesize <= 3
          return true if R.digits?(value)
          return false unless lower_words?(value) && command_before?(from)
          following = @text.index(NOT_WORD_SPACE, stop)
          following = following && following < limit ? slice(following, [@text.index(ANY_BLANK, following) || @size, limit].min) : ''
          !AFTER_WORDS[R.strip(R.lower(following), '.,')]
        end

        # ---- Other forms ----
        SETTER = /(?:[sS]et(?:Request)?Header|(?<=\.)[hH]eader|(?<=\.)Add|[aA]ddHeader|setenv|putenv|define|setdefault|getenv|(?<=\.)(?:get|set|put|append|fetch))\([ \t]*(["'])([^"'\r\n]{2,128})\1[ \t]*,[ \t]*(["'])([^"'\r\n]+)\3/n
        FLAG_ITEM = /(["'])--?([A-Za-z][A-Za-z0-9_.-]{1,127})\1[ \t]*,[ \t\r\n]*(["'])([^"'\r\n-][^"'\r\n]*)\3/n
        NAME_VALUE = /(?<![A-Za-z0-9_-])["']?(?:name|key)["']?[ \t]*[:=][ \t]*(["'])([^"'\r\n]{2,128})\1[ \t\r\n,;]*["']?value["']?[ \t]*[:=][ \t]*(["'])([^"'\r\n]+)\3/n
        YAML_VALUE = /(?:\A|\n)[ \t]*(?:- )?(?:name|key):[ \t]*["']?([A-Za-z_][A-Za-z0-9_.-]{1,127})["']?[ \t]*\r?\n[ \t]*value:[ \t]*["']?([^"'\r\n]+)/n
        TWO_ITEMS = /(?<![A-Za-z0-9_])[\[(][ \t]*(["'])([^"'\r\n]{2,128})\1[ \t]*,[ \t]*(["'])([^"'\r\n]+)\3[ \t]*[\])]/n
        FORM_DATA = /name="([^"\r\n]{2,128})"(?:;[^\r\n]*)?\r?\n(?:[A-Za-z-]+:[^\r\n]*\r?\n){0,32}\r?\n([^\r\n]+)(?=\r?\n--)/n
        METHOD = /(?:\.p|[a-z]P)assword\([ \t]*(["'])([^"'\r\n]+)\1[ \t]*\)/n
        AUTH_PAIR = /(?<![A-Za-z0-9_])auth[ \t]*=[ \t]*\([ \t]*(["'])[^"'\r\n]*\1[ \t]*,[ \t]*(["'])([^"'\r\n]+)\2[ \t]*\)/n
        ENTRY = /<[A-Za-z][A-Za-z0-9_:-]*[ \t][^<>]{0,1000}?(?:name|key)=(["'])([^"'<>\r\n]{2,128})\1[^<>]*>([^<>\r\n]+)<\//n
        TAG = /<(?:[A-Za-z0-9_]+:)?([A-Za-z_][A-Za-z0-9_.-]{0,127})(?:[ \t][^<>]*)?>(?:[ \t\r\n]*<!\[CDATA\[)?([^<>\]]+)(?:\]\]>[ \t\r\n]*)?<\//n
        USER_TAG = CredentialRule.regex('<(?:user|username|login)>[^<>]+</[a-z]+>[ \t\r\n]*\Z', I)
        FOREIGN = CredentialRule.regex('(?<![A-Za-z0-9_])(?:' + FOREIGN_WORDS.map { |word| [word, word.upcase].uniq.map { |form| CredentialRule.narrow(form) } }.flatten.join('|') +
                                       ')[ \t]*[:=][ \t]*([!-~]{6,})', I)
        NETRC = /(?:\A|\n)[ \t]*(?:machine[ \t]+[^ \t\r\n]+|default)[ \t\r\n]+login[ \t]+[^ \t\r\n]+[ \t\r\n]+(?:account[ \t]+[^ \t\r\n]+[ \t\r\n]+)?password[ \t]+([^ \t\r\n]+)/n
        STATEMENT = %r{(?:IDENTIFIED\ BY|(?<=[\ \n])PASSWORD|(?<=\A)PASSWORD)[\ \t]+'([^'\r\n]+)'
                       |\#define[\ \t]+([A-Za-z_][A-Za-z0-9_]*)[\ \t]+"([^"\r\n]+)"
                       |-pass(?:in|out)[\ \t]+pass:([^\ \t\r\n"']+)
                       |(?<![A-Za-z0-9_])curl(?=[\ \t])[^\r\n]{0,1000}?[\ \t](?:-u|--user)[\ \t]+["']?[^\ \t\r\n:"'$]+:([^\ \t\r\n"']+)
                       |(?:password|passwd)\ '([^'\ \r\n]+)'(?=\ )}xn
        STATEMENT_HINT = /IDENTIFIED BY|PASSWORD[ \t]+'|#define|-pass(?:in|out)|curl[ \t]|passw(?:or)?d '/n
        LONG_WORD = %r{ [A-Za-z0-9+/_=.-]{16,}(?![A-Za-z0-9+/_=-])}n
        IS = %r{\ (?:is\ ?:?|->|:\ is)\ +["'`]?([^\ \t\r\n"'`]+)}in
        IS_NAME = /(?<![A-Za-z0-9])(password|passwd|passphrase|passcode|pin|api key|access token|secret key)\z/in
        # [what the text must hold, the form, group of the name, group of the value]
        FORMS = [[/\([ \t]*["']/n, SETTER, 2, 4], [/["']--?[A-Za-z]/n, FLAG_ITEM, 2, 4], [/value["']?[ \t]*[:=]/n, NAME_VALUE, 2, 4], ['</', ENTRY, 2, 3],
                 ['value:', YAML_VALUE, 1, 2], ['name="', FORM_DATA, 1, 2]].freeze
        def holds?(hint) = hint.is_a?(String) ? @text.include?(hint) : hint.match?(@text)
        def each_match(pattern)
          position = 0
          while @text.byteindex(pattern, position)
            match = $~
            position = match.byteoffset(0)[1]
            yield match
          end
        end
        def named_edits(name, from, to)
          kind = R.kind(name)
          return authorization_edits(from, to, true, false, true) if kind.cls == 'H'
          return cookie_edits(from, to) if kind.cls == 'K'
          value = slice(from, to)
          !kind.cls.empty? && value != MARK && R.quoted_value?(value, kind) ? [[from, to, MARK]] : []
        end
        def other_edits
          found = []
          FORMS.each do |hint, form, name, value|
            each_match(form) { |match| found.concat(named_edits(match[name], *match.byteoffset(value))) } if holds?(hint)
          end
          each_match(TWO_ITEMS) { |match| found.concat(named_edits(match[2], *match.byteoffset(4))) if R.mixed?(match[4]) || match[4].include?(' ') } if holds?(/[\[(][ \t]*["']/n)
          [['assword(', METHOD, 2], [/auth[ \t]*=/n, AUTH_PAIR, 3]].each do |hint, form, value|
            each_match(form) { |match| found << [*match.byteoffset(value), MARK] if R.quoted_value?(match[value], PASSWORD) } if holds?(hint)
          end
          each_match(FOREIGN) do |match|
            value = match[1]
            found << [*match.byteoffset(1), MARK] if closed?(match.byteoffset(0)[1]) && R.mixed?(value) && !STANDARD.match?(value) && !R.reference?(value, value, '')
          end
          each_match(TAG) { |match| found.concat(tag_edits(match)) } if holds?('</')
          each_match(NETRC) { |match| found << [*match.byteoffset(1), MARK] } if holds?(/login[ \t]/n) && holds?(/password[ \t]/n)
          each_match(STATEMENT) { |match| found.concat(statement_form(match)) } if holds?(STATEMENT_HINT)
          found.concat(blank_edits).concat(sentence_edits)
        end
        def tag_edits(match)
          kind = R.kind(match[1])
          return [] if kind.cls.empty?
          from, to = match.byteoffset(2)
          if kind.last == 'pass' && USER_TAG.match?(slice([match.byteoffset(0)[0] - 200, 0].max, match.byteoffset(0)[0]))
            kind = Kind.new('C', 'pass', false, false, true, kind.name)
          end
          value = match[2]
          first = value.index(NOT_WORD_SPACE)
          return [] unless first
          last = value.rindex(NOT_WORD_SPACE) + 1
          to = from + last
          from += first
          value = value.byteslice(first, last - first)
          return [] if value.end_with?(':') || value.include?("\n") || (kind.cls == 'C' && kind.last == 'pass' && kind.owner && value.include?(' '))
          R.quoted_value?(value, kind) ? [[from, to, MARK]] : []
        end
        # SQL, #define, openssl -passin, curl -u, password 'x'
        def statement_form(match)
          [1, 3, 4, 5, 6].filter_map do |group|
            value = match[group]
            next if value.nil? || value == MARK || (group == 3 && R.kind(match[2]).cls != 'C') || (group == 6 && !R.mixed?(value))
            [*match.byteoffset(group), MARK] if R.quoted_value?(value, PASSWORD)
          end
        end
        # A name and a token with one blank between: aws_secret_access_key wJalr...
        def blank_edits
          found = []
          done = 0
          each_match(LONG_WORD) do |match|
            from, to = match.byteoffset(0)
            start = from
            start -= 1 while start > done && from - start < 64 && (code = @text.getbyte(start - 1)) && (ALNUM[code] || code == 95 || code == 45)
            next if from - start < 5 || digit_or_dash?(start) || (start.positive? && PLAIN_NAMES[@text.getbyte(start - 1)])
            done = to
            kind = R.kind(slice(start, from))
            next unless kind.clear_or_secret?
            value = R.bare(@text.byteslice(from + 1, to - from - 1))
            found << [from + 1, from + 1 + value.bytesize, MARK] if R.token?(value) && !R.digest?(value) && !R.wordy?(value) && !R.path?(value)
          end
          found
        end
        def digit_or_dash?(position) = !letter?(position) && byte(position) != 95
        # password is x
        def sentence_edits
          found = []
          each_match(IS) do |match|
            from = match.byteoffset(0)[0]
            name = IS_NAME.match(slice([from - 16, 0].max, from))&.[](1)
            next unless name
            value = R.bare(match[1])
            start = match.byteoffset(1)[0]
            next if value.empty? || !closed?(start + value.bytesize)
            sure = if %w[pin passcode].include?(R.kind(name.tr(' ', '_')).last)
                     false
                   else
                     R.mixed?(value) && !R.placeholder?(value, PLAIN) && !STANDARD.match?(value) && !value.match?(/\A[0-9]+[a-z]+\Z/n)
                   end
            found << [start, start + value.bytesize, MARK] if sure
          end
          found
        end

        # ---- Text that begins like JSON and is none: cut JSON, a mapping of another language ----
        # The end of a string at its quote (an odd run of backslashes escapes a quote), or nil.
        def string_end(position)
          quote = @text.byteslice(position, 1)
          at = position + 1
          while (at = @text.index(quote, at))
            before = at - 1
            before -= 1 while before > position && @text.getbyte(before) == 92
            return at + 1 if (at - 1 - before).even?
            at += 1
          end
          nil
        end
        MEMBER_STOP = /["'\[\](){}]/n
        def member_end(position, limit = @size)
          depth = 0
          while (position = @text.index(MEMBER_STOP, position)) && position < limit
            case @text.getbyte(position)
            when 34, 39
              position = string_end(position) || @size
              next
            when 123, 91, 40 then depth += 1
            else
              depth -= 1
              return position + 1 if depth.zero?
            end
            position += 1
          end
          @size
        end
        def member_value(position)
          code = byte(position)
          return string_end(position) || @size if [34, 39].include?(code)
          return member_end(position) if [123, 91, 40].include?(code)
          @text.index(/[,}\] \t\r\n\v\f]/n, position) || @size
        end
        # One pass over the quoted strings: each name of the catalog loses its value.
        def member_edits
          found = []
          position = 0
          while (position = @text.index(/["']/n, position)) && (stop = string_end(position))
            colon = @text.index(/[^ \t\r\n]/n, stop)
            if colon && byte(colon) == 58 && R.published?(slice(position + 1, stop - 1))
              quote = @text.byteslice(position, 1)
              value = @text.index(/[^ \t\r\n]/n, colon + 1) || @size
              stop = member_value(value)
              found << [value, stop, quote + MARK + quote]
            end
            position = stop
          end
          found
        end
        LOOSE_NAME = /"([^"\\\r\n]{1,128})"[ \t\r\n]*:[ \t\r\n]*/n
        # The same with the escapes undone: "name": value anywhere, the quotes of the outer string are gone.
        def loose_edits_of_members
          found = []
          read = 0
          each_match(LOOSE_NAME) do |match|
            next if match.byteoffset(0)[0] < read || !R.published?(match[1])
            value = match.byteoffset(0)[1]
            stop = member_value(value)
            if byte(value) == 34
              last = byte(stop - 1) == 34 && stop > value + 1 ? stop - 1 : stop
              found << [value + 1, last, MARK] if last > value + 1
            elsif stop > value
              found << [value, stop, MARK]
            end
            read = stop
          end
          found
        end

        # Every edit of this view. cut: the text begins like JSON; whole: this is the text itself, not an unescaped view.
        def edits(cut, whole)
          shapes = R.shape_runs(@text)
          return [[0, @size, MARK]] if shapes.include?([0, @size]) # the text is one credential
          found = shapes.map { |start, stop| [start, stop, MARK] }
          if @text.include?('/') || @text.include?('?')
            found.concat(user_info_edits)
            urls.each { |start, stop| found.concat(url_edits(start, stop)) }
            found.concat(joined_shapes(shapes)) unless shapes.empty?
          end
          found.concat(whole ? member_edits : loose_edits_of_members) if cut
          found.concat(pair_edits, flag_edits, other_edits)
          found.select { |start, stop, _| start < stop }
        end
        # The URL steps once more on the text where every known shape is one word, so that ?a=Basic abc&token=x is read to its end.
        def joined_shapes(shapes)
          text = @text.dup
          shapes.each { |start, stop| text.bytesplice(start, stop - start, 'x' * (stop - start)) }
          joined = Text.new(text)
          joined.user_info_edits + joined.urls.flat_map { |start, stop| joined.url_edits(start, stop) }
        end
      end

      PERCENT = /(?:%[0-9A-Fa-f]{2})+/n
      # Percent escapes undone, each sequence read as UTF-8.
      def narrow_escapes(value)
        value.gsub(PERCENT) { |run| narrow([run.delete('%')].pack('H*').force_encoding(Encoding::UTF_8).scrub) }
      end

      # ---- One exported string ----
      class NotJson < StandardError; end
      class Document
        R = CredentialRule
        MARK = REDACTED
        QUOTED_MARK = ('"' + REDACTED + '"').freeze
        DEPTH = 32
        # source: the string as it is exported; it is only read when known secrets are looked for.
        def initialize(text, source, known)
          @text = text
          @source = source
          @known = known
        end
        def edits
          found = @known ? @known.call(@source).map { |start, stop| [start, stop, MARK] } : []
          return found if SHORT_WORDS.match?(@text)
          first = @text.index(FIRST) || @text.bytesize
          code = @text.getbyte(first)
          cut = [123, 91].include?(code)
          if cut || code == 34
            begin
              return found.concat(json_edits(first))
            rescue NotJson
              nil
            end
          end
          found.concat(text_edits(cut))
        end
        FIRST = CredentialRule.regex('[^' + SPACE + ']')
        # A few plain words: no separator, no quote and no escape, and too short for a key without one. Only "password is x",
        # "Bearer x" and "Basic x" could hold a credential here.
        SHORT_WORDS = /\A(?!.*(?: is |b(?:earer|asic) ))[A-Za-z0-9 ,.]{0,19}\z/in

        # The rule on the text and then on the same text with one level of escapes undone, up to four levels. Each edit is
        # mapped back to the place its characters came from.
        def text_edits(cut)
          found = Text.new(@text).edits(cut, true)
          text = @text
          origins = []
          VIEWS.times do
            text, origin = R.undo(text)
            break unless text
            origins.unshift(origin)
            Text.new(text).edits(cut, false).each do |start, stop, mark|
              origins.each do |step|
                start = step.start(start)
                stop = step.stop(stop)
              end
              found << [start, stop, mark]
            end
          end
          found
        end

        # A strict reader that keeps source positions. It raises NotJson for anything else, and past 32 levels.
        def json_edits(first)
          @found = []
          @brackets = []
          @atoms = @text.include?('PRIVATE KEY-----') ? [] : nil
          position = skip(value(first, '', 0, nil, true))
          raise NotJson unless position == @text.bytesize
          return cut_key_edits || @found.concat(member_forms)
        end
        def skip(position)
          position += 1 while (code = @text.getbyte(position)) && (code == 32 || code == 10 || code == 13 || code == 9)
          position
        end
        STRING = /\G"([^"\\\x00-\x1f]*+(?:\\(?:["\\\/bfnrt]|u[0-9A-Fa-f]{4})[^"\\\x00-\x1f]*+)*+)"/n
        JSON_ESCAPE = /\\(?:u([0-9A-Fa-f]{4})(?:(?<=[dD][89abAB]..)\\u([dD][c-fC-F][0-9A-Fa-f]{2}))?|(["\\\/bfnrt]))/n
        WIDE_ESCAPE = Regexp.new(JSON_ESCAPE.source)
        SHORT = {'b' => "\b", 'f' => "\f", 'n' => "\n", 'r' => "\r", 't' => "\t"}.freeze
        # [end of the string, its text, the Origin of its characters or nil when it holds no escape].
        def string(position)
          raise NotJson unless @text.byteindex(STRING, position)
          stop = $~.byteoffset(0)[1]
          raw = $~[1]
          return [stop, raw, nil] unless raw.include?('\\')
          origin = Origin.new
          shift = 0
          decoded = raw.gsub(JSON_ESCAPE) do |escape|
            match = $~
            code = match[1] && match[1].to_i(16)
            code = 0x10000 + ((code - 0xD800) << 10) + match[2].to_i(16) - 0xDC00 if match[2]
            start = match.begin(0)
            origin.add(start - shift, 1, start, start + escape.bytesize)
            shift += escape.bytesize - 1
            code ? [CredentialRule.narrow_code(code)].pack('C') : SHORT[match[3]] || match[3]
          end
          [stop, decoded, origin]
        end
        # The string as it was written, for the search of known secrets.
        def wide(start, stop, decoded)
          return decoded if decoded.ascii_only?
          raw = if @source.ascii_only? then @source.byteslice(start, stop - start)
                else (@wide ||= @source.encode(Encoding::UTF_32LE)).byteslice(start * 4, (stop - start) * 4).encode(Encoding::UTF_8)
                end
          raw.gsub(WIDE_ESCAPE) do
            code = $~[1] && $~[1].to_i(16)
            code = 0x10000 + ((code - 0xD800) << 10) + $~[2].to_i(16) - 0xDC00 if $~[2]
            code ? (code.between?(0xD800, 0xDFFF) ? "\uFFFD" : [code].pack('U')) : SHORT[$~[3]] || $~[3]
          end
        end
        NUMBER = /\G-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/n
        LITERAL = /\G(?:true|false|null|NaN|-?Infinity)/n
        # Reads one value under a name (path) and records its edits; members is where the members of its object start. The end.
        def value(position, path, depth, members, open)
          position = skip(position)
          raise NotJson if depth > DEPTH || position >= @text.bytesize
          hidden = open && !path.empty? && R.published?(path)
          code = @text.getbyte(position)
          return string_value(position, path, members, open, hidden) if code == 34
          return container(position, code, path, depth, members, open, hidden) if [123, 91].include?(code)
          number = @text.byteindex(NUMBER, position)
          raise NotJson unless number || @text.byteindex(LITERAL, position)
          stop = $~.byteoffset(0)[1]
          if open && (hidden || (number && R.new_name?(path) && R.number_value?($~[0], member_kind(path, members))))
            @found << [position, stop, QUOTED_MARK]
          end
          stop
        end
        def string_value(position, path, members, open, hidden)
          stop, decoded, origin = string(position)
          return stop unless open
          @atoms&.push([position, stop, @brackets.reverse.join])
          if decoded.empty?
            @found << [position, stop, QUOTED_MARK] if hidden
          elsif hidden || (!path.empty? && R.new_name?(path) && !(kind = member_kind(path, members)).cls.empty? && R.quoted_value?(decoded, kind))
            @found << [position + 1, stop - 1, MARK]
          else
            add_inner(position + 1, origin, Document.new(decoded, @known && wide(position + 1, stop - 1, decoded), @known).edits)
          end
          stop
        end
        # The edits of a decoded string, mapped back into its JSON text.
        def add_inner(start, origin, edits)
          return if edits.empty?
          R.merge(edits).each do |from, to, mark|
            mark = mark.gsub(/["\\]/n) { |char| '\\' + char } if mark != MARK
            @found << [start + (origin ? origin.start(from) : from), start + (origin ? origin.start(to) : to), mark]
          end
        end
        def container(position, code, path, depth, members, open, hidden)
          start = position
          atoms = @atoms&.length
          close = code == 123 ? 125 : 93
          position = skip(position + 1)
          @brackets << close.chr
          inside = open && !hidden
          if @text.getbyte(position) == close
            position += 1
          else
            members = position if close == 125
            loop do
              name = path
              if close == 125
                raise NotJson unless @text.getbyte(position) == 34
                stop, name, origin = string(position)
                if inside
                  add_inner(position + 1, origin, R.shape_runs(name).map { |from, to| [from, to, MARK] })
                  add_inner(position + 1, origin, @known.call(wide(position + 1, stop - 1, name)).map { |from, to| [from, to, MARK] }) if @known
                end
                position = skip(stop)
                raise NotJson unless @text.getbyte(position) == 58
                position += 1
                name = path + '.' + name unless path.empty?
              end
              position = skip(value(position, name, depth + 1, members, inside))
              case @text.getbyte(position)
              when 44 then position = skip(position + 1)
              when close then break position += 1
              else raise NotJson
              end
            end
          end
          @brackets.pop
          if hidden
            @found << [start, position, QUOTED_MARK]
            @atoms[atoms..] = [[start, position, @brackets.reverse.join]] if @atoms
          end
          position
        end
        USER_MEMBER = /"(?:user|user_?name|login|e-?mail|uid|usr|user_?id)"[ \t\r\n]*:[ \t\r\n]*"[^" ]+"/in
        USER_MEMBER_LOOK = 400
        # The kind of a member; beside a member that names a user its pass is a password.
        def member_kind(path, members)
          kind = R.kind(path)
          return kind unless members && (kind.cls == 'P' || (kind.cls == 'A' && kind.last == 'pass'))
          USER_MEMBER.match?(@text.byteslice(members, USER_MEMBER_LOOK)) ? R.beside_user(kind) : kind
        end
        # A private key without its END line: nothing after it is shown, and the open brackets are closed.
        def cut_key_edits
          (@atoms || []).each do |start, stop, close|
            atom = @text.byteslice(start, stop - start)
            next unless atom.byteindex(KEY_BEGIN) && !atom.byteindex(KEY_END, $~.byteoffset(0)[1])
            next if close == R.strip(@text.byteslice(stop, @text.bytesize), " \t\r\n")
            return @found.select { |edit| edit[0] < stop } + [[stop, @text.bytesize, close]]
          end
          nil
        end
        # {"name": "DB_PASSWORD", "value": "x"} and ["--password", "x"], anywhere in the document.
        def member_forms
          found = []
          view = Text.new(@text)
          if view.holds?(/value["']?[ \t]*[:=]/n)
            view.each_match(Text::NAME_VALUE) do |match|
              kind = R.kind(match[2])
              given = match[4]
              hide = case kind.cls
                     when 'H' then !Text.new(given).authorization_edits(0, given.bytesize, true, false, true).empty?
                     when 'K' then !Text.new(given).cookie_edits(0, given.bytesize).empty?
                     when 'C', 'S', 'P' then given != MARK && R.quoted_value?(given, kind)
                     end
              found << [*match.byteoffset(4), MARK] if hide
            end
          end
          item = lambda do |match|
            kind = R.kind(match[2])
            found << [*match.byteoffset(4), MARK] if %w[C S P].include?(kind.cls) && R.quoted_value?(match[4], kind)
          end
          view.each_match(Text::FLAG_ITEM, &item) if view.holds?(/["']--?[A-Za-z]/n)
          view.each_match(Text::TWO_ITEMS) { |match| item.call(match) if R.mixed?(match[4]) } if view.holds?(/[\[(][ \t]*["']/n)
          found
        end
      end
    end
  end
end
