using System.Text;

namespace TraceAI.AutoInstrumentation.Wire;

/// <summary>One value of a JSON text with the place it has in that text, so that a value can be replaced and every other character of
/// the text (blanks, the spelling of numbers, escapes, order, repeated names) stays. The parser is strict; it also reads NaN and
/// Infinity.</summary>
internal sealed class JsonPart
{
    internal const int MaxDepth=32;
    /// <summary>'"' a string, '{' an object, '[' an array, '0' a number, 't' true, false, NaN or Infinity, 'n' null.</summary>
    internal char Kind;
    /// <summary>The value is text[Start..End], the quotes of a string included.</summary>
    internal int Start,End;
    /// <summary>A string with its escapes undone.</summary>
    internal string Text="";
    /// <summary>The members of an object or the items of an array; Names holds the names of the members.</summary>
    internal List<JsonPart> Items=[],Names=[];
    private int[]? source;
    /// <summary>Where character index of Text starts in the source (Text.Length: the closing quote).</summary>
    internal int Source(int index)=>source==null?Start+1+index:source[index];
    /// <summary>The string is written with escapes.</summary>
    internal bool Escaped=>source!=null;

    /// <summary>The JSON value that fills text from start on (blanks around it are allowed), or null when it is no JSON or has more than
    /// depth levels (then deep is true). node is called for every value.</summary>
    internal static JsonPart? Parse(string text,int start,Action node,out bool deep,int depth=MaxDepth)
    {
        var reader=new Reader(text,node,depth);
        int end=start;
        var part=reader.Value(ref end,0);
        deep=reader.Deep;
        return part!=null&&Reader.Skip(text,end)==text.Length?part:null;
    }
    private sealed class Reader(string text,Action node,int most)
    {
        internal bool Deep;
        internal static int Skip(string text,int at) { while(at<text.Length&&text[at] is ' ' or '\t' or '\r' or '\n') at++; return at; }
        private static readonly string[] Words=["true","false","null","NaN","Infinity","-Infinity"];
        internal JsonPart? Value(ref int at,int depth)
        {
            at=Skip(text,at);
            if(depth>most) { Deep=true; return null; }
            if(at>=text.Length) return null;
            node();
            char c=text[at];
            if(c=='"') return String(ref at);
            var part=new JsonPart { Start=at };
            if(c is '{' or '[')
            {
                char close=c=='{'?'}':']';
                part.Kind=c; at=Skip(text,at+1);
                if(at<text.Length&&text[at]==close) { part.End=++at; return part; }
                while(true)
                {
                    if(c=='{')
                    {
                        if(at>=text.Length||text[at]!='"'||String(ref at) is not {} name) return null;
                        part.Names.Add(name);
                        at=Skip(text,at);
                        if(at>=text.Length||text[at]!=':') return null;
                        at++;
                    }
                    if(Value(ref at,depth+1) is not {} item) return null;
                    part.Items.Add(item);
                    at=Skip(text,at);
                    if(at>=text.Length) return null;
                    if(text[at]==',') { at=Skip(text,at+1); continue; }
                    if(text[at]!=close) return null;
                    part.End=++at;
                    return part;
                }
            }
            int end=Number(at);
            if(end>at) { part.Kind='0'; part.End=at=end; return part; }
            foreach(string word in Words)
                if(string.CompareOrdinal(text,at,word,0,word.Length)==0) { part.Kind=word=="null"?'n':'t'; part.End=at+=word.Length; return part; }
            return null;
        }
        private int Digits(int at) { while(at<text.Length&&text[at] is >= '0' and <= '9') at++; return at; }
        private int Number(int start)
        {
            int at=start; if(text[at]=='-') at++;
            if(at>=text.Length||text[at] is not (>= '0' and <= '9')) return start;
            at=text[at]=='0'?at+1:Digits(at);
            if(at<text.Length&&text[at]=='.'&&Digits(at+1) is var fraction&&fraction>at+1) at=fraction;
            if(at<text.Length&&text[at] is 'e' or 'E')
            {
                int power=at+1; if(power<text.Length&&text[power] is '+' or '-') power++;
                if(Digits(power) is var exponent&&exponent>power) at=exponent;
            }
            return at;
        }
        private JsonPart? String(ref int at)
        {
            var part=new JsonPart { Kind='"',Start=at };
            int first=++at;
            while(at<text.Length&&text[at] is not ('"' or '\\')&&text[at]>=' ') at++;
            if(at>=text.Length||text[at]<' ') return null;
            if(text[at]=='"') { part.Text=text[first..at]; part.End=++at; return part; }
            var value=new StringBuilder(); var places=new List<int>();
            value.Append(text,first,at-first);
            for(int k=first;k<at;k++) places.Add(k);
            while(true)
            {
                if(at>=text.Length||text[at]<' ') return null;
                char c=text[at];
                places.Add(at);
                if(c=='"') break;
                if(c!='\\') { value.Append(c); at++; continue; }
                char escape=at+1<text.Length?text[at+1]:'\0';
                if(escape=='u')
                {
                    if(at+6>text.Length||!ushort.TryParse(text.AsSpan(at+2,4),System.Globalization.NumberStyles.AllowHexSpecifier,null,out ushort unit)) return null;
                    value.Append((char)unit); at+=6; continue;
                }
                char plain=escape switch { '"' or '\\' or '/'=>escape,'b'=>'\b','f'=>'\f','n'=>'\n','r'=>'\r','t'=>'\t',_=>'\0' };
                if(plain=='\0') return null;
                value.Append(plain); at+=2;
            }
            part.Text=value.ToString(); part.source=places.ToArray(); part.End=++at;
            return part;
        }
    }
}
