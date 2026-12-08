"""Prints reference outputs for a fixture review; not part of the suite."""

import base64
import hashlib
import json
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[2]
SPEC = REPOSITORY / "spec" / "auto-instrumentation"

NODES = 16384
CHARS = 4194304
LIMIT = 185000
WIDTH = 900


def _reference():
    import importlib.util

    spec = importlib.util.spec_from_file_location("generate_privacy_fixtures", SPEC / "generate_privacy_fixtures.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Reference(json.loads((SPEC / "privacy.json").read_text(encoding="utf-8")))


def _js(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _nest(depth, leaf):
    value = leaf
    for _ in range(depth):
        value = {"k": value}
    return value


def _layers(text, count):
    for _ in range(count):
        text = _js(text)
    return text


def _describe(error):
    return type(error).__name__ + ": " + str(error)[:500]


class _Printer:
    def __init__(self):
        self.ref = None
        self.payload = {}

    @staticmethod
    def key(group, index):
        return "p%02d%03d" % (group, index)

    def call(self, value, secrets, path, depth, framed, budget=None):
        if budget is None:
            return self.ref.scrub(value, path=path, secrets=tuple(secrets), _depth=depth, framed=framed)
        return self.ref.scrub(value, path=path, secrets=tuple(secrets), _depth=depth, _budget=budget, framed=framed)

    def case(self, group, index, value, secrets, path="", depth=0, framed=True, nest=0, charged=False, keep_out=True,
             extra=None, replaced=None):
        entry = {"in": value, "secrets": list(secrets), "path": path, "depth": depth, "framed": framed}
        if nest:
            entry["nest"] = nest
        if extra:
            entry.update(extra)
        budget = [NODES, CHARS] if charged else None
        try:
            try:
                out = self.call(value, secrets, path, depth, framed, budget)
            except Exception as error:
                if budget is not None and type(error).__name__ in ("PathBudget", "EscapedBudget"):
                    entry["path_budget"] = _describe(error)
                    out = self.ref.credentials["replacement"]
                else:
                    raise
            if not keep_out and out == value:
                entry["out"] = None
                entry["out_equals_in"] = True
            elif replaced is not None and isinstance(value, str) and out == value.replace(replaced, "<redacted>"):
                entry["out"] = None
                entry["out_equals_in_with_replaced"] = replaced
            else:
                entry["out"] = out
        except Exception as error:
            entry["out"] = None
            entry["error"] = _describe(error)
        if budget is not None:
            entry["charges"] = {"nodes": NODES - budget[0], "text": CHARS - budget[1]}
        self.payload[self.key(group, index)] = entry

    def variants(self, value, calls):
        out = []
        for name, secrets, depth, framed in calls:
            try:
                result = self.call(value, secrets, "", depth, framed)
            except Exception as error:
                result = {"error": _describe(error)}
            for held in out:
                if held[0] == result:
                    held[1].append(name)
                    break
            else:
                out.append([result, [name]])
        return out


def _group01(p):
    marker, plain = "MRKv8Qz3Hh2Lp", "plainvalue123"
    deep_short = _layers(_js({"y": "cd" * 300, "z": [1, 2, 3]}), 3)
    deep_long = _layers(_js({"y": "cd" * 2000, "z": [1, 2, 3]}), 3)

    def spaced(n):
        return _layers(_js({"x": "ab" * 400}), n)

    makers = [
        lambda m: "pre " + _js({"k": m, "v": deep_short}) + " post",
        lambda m: "pre " + _js([m, deep_short, [4, 5, 6]]) + " post",
        lambda m: 'pre "k": ' + _js({"s": m, "a": [0] * 200, "v": deep_short}) + " post",
        lambda m: "pre " + _js({"k": m, "a": [0] * 1000, "v": deep_long}) + " post",
        lambda m: 'pre "k": ' + _js({"s": m, "a": [0] * 1000, "v": deep_long}) + " post",
        lambda m: 'note {"k": "' + m + '", "v": ' + _js(spaced(3)) + "} end",
        lambda m: 'note {"k": "' + m + '", "v": ' + _js(spaced(4)) + "} end",
    ]
    for i, make in enumerate(makers):
        p.case(1, 2 * i + 1, make(marker), [marker], charged=True, replaced=marker)
        p.case(1, 2 * i + 2, make(plain), [marker], charged=True, keep_out=False)


def _group02(p):
    marker = "PLNTq7Zr4kXw9"

    def field(value):
        nested = _js({"s": value, "a": [0] * 50, "x": "ab" * 400})
        nested = _layers(nested, 3)
        return '"k": ' + _js(nested)

    p.case(2, 1, "pre " + field("<redacted>") + " post", [marker], charged=True, keep_out=False)
    p.case(2, 2, "pre " + field(marker) + " post", [marker], charged=True, replaced=marker)


def _group03(p):
    rows = [
        ("\"{x: TAILV8C0819,pass:\"", ["x: TAILV8C08", "819,pass"]),
        ("\"pass\\\": 1.5}\"\":TAILVF\"", ["\": 1.5}\""]),
    ]
    for r, (text, secrets) in enumerate(rows):
        for d, depth in enumerate((0, 30, 31)):
            p.case(3, 3 * r + d + 1, _nest(depth, text), secrets, path="message", nest=depth)


def _group04(p):
    text = "\"pass\\\": 1.5}\"\":TAILVF\""
    secrets = ["\": 1.5}\""]
    at = 16
    index = 0
    for n in (1030, 2100):
        for c in (" ", "\n"):
            for depth in (0, 30, 31):
                index += 1
                pad = c * n
                p.case(4, index, _nest(depth, text[:at] + pad + text[at:]), secrets, path="message", nest=depth,
                       extra={"pad": [c, n]})


def _group05(p):
    rows = [
        ('log {"m":": ghp_PLNTR2c4Zku64oXPLNTR2c4Zku64oX see = \\"password\\": \\"PLNT7JoQYfhXjZViYqv2HN\\" PLNTfillUWaC & sk-proj-PLNTYNTkWeaKTbYMb log"} end',
         ["p_PLNTR2c4Zku64oXPLNT", '64oX see = "pas']),
        ('" "password": "PLNTleft and PLNTcopy and PLNTright" and PLNTcopy and PLNTsecond tail', ['assword"', "PLNTsecond"]),
        ('}["TAILVD9E0F93B"] pwd="]"="Authorization" password=', ["MK181385", '="Author', '9E0F93B"] pwd="]"']),
        ('\\":\\"key\\" password=a b,\\""=MK051B424C x \\true pwd=', ["MK051B424C", '\\"key\\" p']),
        ('"={{\\": pwd=client_secret\\"wd": "MK523BE86C56"} pwd=', ['": pwd=client_sec']),
    ]
    for r, (text, secrets) in enumerate(rows):
        p.case(5, 2 * r + 1, text, secrets, framed=True)
        p.case(5, 2 * r + 2, text, secrets, framed=False)


def _group06(p):
    rows = [
        ("\n\"jfFRNgQqM\\ud83d\\udd11j\\tDDxZ+\"", ["jfFRNgQqM", "gQqM\U0001F511j\tDDxZ+"]),
        ("\n  \"detail \\\\\\n https:\\/\\/example.invalid\\/x?mode=debug#tag=ok&access_token=PLNT0WKExLjXJ8uL5KjfrGRx&keep=world ;  \\u00e9 fin\"",
         ["mode=debug#ta", "//example.invalid/x?mod"]),
    ]
    for r, (text, secrets) in enumerate(rows):
        p.case(6, 2 * r + 1, text, secrets, framed=True)
        p.case(6, 2 * r + 2, text, secrets, framed=False)


def _group07(p):
    first = "{ok%22\\\"SetCookie\\\"=\nTAILV0121CD}"
    second = "'api_key'\":\"TAILV28C038\"{ok%22\\\"SetCookie\\\"=\nTAILV0121CD}"
    second_secrets = ["y'\":\"TAILV28C0", "tCookie\\", "\"=\nTAILV0"]
    rows = [
        (first, ["\"=\nTAILV0"], 0),
        (first, ["\"=\nTAILV0"], 30),
        (second, second_secrets, 0),
        (second, second_secrets, 30),
        ("\t{Cookie = \n TAILV1446EF\\\"passwd%3D 'MKE5946F5F]", ["kie = \n TAILV144", " \n TAILV1446EF"], 0),
        ("key\"\":\"TAILVE40358\\\"{\"pwd\": true, \"access_token\": \"TAILVC3413C\", \"SetCookie\": 1.5}",
         ["\": true, \"", "access_toke", "d\": true,"], 29),
    ]
    for r, (text, secrets, depth) in enumerate(rows):
        p.case(7, r + 1, _nest(depth, text), secrets, path="message", nest=depth)


def _group08(p):
    leaf = "[authTAILEB35EBauth\"\""
    secrets = ["uthTAILEB3", "LEB35EBauth\"\""]
    values = [_js(leaf), "note " + _js(leaf) + " end", leaf]
    for r, value in enumerate(values):
        p.case(8, 2 * r + 1, value, secrets, path="message", framed=True)
        p.case(8, 2 * r + 2, value, secrets, path="message", framed=False)


def _group09(p):
    text = "{x \\\"Cookie\\\"=\nTAILV285BE9\""
    secrets = ["\"Cookie\\\"=\nT", "\\\"=\nTAILV", "\\\"=\nTAILV28"]
    p.case(9, 1, _nest(31, text), secrets, path="message", framed=False, nest=31)


def _group10(p):
    value = "PLNTq7Zr4kXw9"
    rows = [
        ("see https://example.invalid/object?%74oken=" + value + "&model=keep&%74oken=second#anchor next", []),
        ("https://e.invalid/p?pass%77ord=" + value + "#frag rest", []),
        ("see https://e.invalid/p?a=1&%74oken=" + value + "&safe=yes#top next", []),
        ("https://e.invalid/p?%73ecret=" + value + "&safe=yes", []),
        ("https://e.invalid/#%74oken=PLNTHead9&PLNTq7Zr4kXw9 next", ["PLNTHead9&PLNTq7Zr4kXw9"]),
        ("/p?%74oken=PLNTHead9&PLNTq7Zr4kXw9 next", ["PLNTHead9&PLNTq7Zr4kXw9"]),
        ("log https://e.invalid/p;a=1;pa%73sword=PLNTHead9#PLNTq7Zr4kXw9 next", ["PLNTHead9#PLNTq7Zr4kXw9"]),
        ("{\"note\": \"https://e.invalid/?a=1&pa%73sword=PLNTHead9&PLNTq7Zr4kXw9 next\"}", ["PLNTHead9&PLNTq7Zr4kXw9"]),
        ("log https://e.invalid/?Co%6Fkie=PLNTHead9#PLNTq7Zr4kXw9=PLNTHead9 next", ["PLNTHead9#PLNTq7Zr4kXw9"]),
        ("https://e.invalid/p?ke%2579=PLNTq7Zr4kXw9&b=PLNTHead9", ["PLNTq7Zr4kXw9&b=PLNTHead9"]),
        ("https://e.invalid/p/ke%2579=PLNTq7Zr4kXw9?b=PLNTHead9", ["PLNTq7Zr4kXw9?b=PLNTHead9"]),
        ("https://e.invalid/p?a=PLNTq7Zr4kXw9&safe=yes", ["PLNTq7Zr4kXw9"]),
    ]
    for r, (text, secrets) in enumerate(rows):
        p.case(10, r + 1, text, secrets, framed=True)


_A = "LQ64F0FD13"
_B = "F0FD13é pxx"
_NAME = '{"LQ64F0FD13\\u00e9 pxx":'
_NAME_ROWS = [
    (_NAME, [_A, _B], 0, ""),
    (_NAME, [_B, _A], 0, ""),
    (_NAME, [_A, _B], 5, ""),
    (_NAME, [_A, _B], 31, ""),
    (_NAME, [_A, _B], 0, "output.value"),
    (_NAME, [_A, _B], 3, "input.value"),
    ("note " + _NAME, [_A, _B], 0, ""),
    ("note " + _NAME, [_A, _B], 31, ""),
    ("x: " + _NAME, [_A, _B], 0, ""),
    ('{ "LQ64F0FD13\\u00e9 pxx" : ', [_A, _B], 0, ""),
    ('{"LQ64F0FD13\\\\ pxx":', [_A, "F0FD13\\ pxx"], 0, ""),
    ('{"LQ64F0FD13\\" pxx":', [_A, 'F0FD13" pxx'], 0, ""),
    ('{"LQ64F0FD13\\n pxx":', [_A, "F0FD13\n pxx"], 0, ""),
    ('{"LQ64F0FD13\\/ pxx":', [_A, "F0FD13/ pxx"], 0, ""),
    ('{"LQ64F0FD13\\u0041 pxx":', [_A, "F0FD13A pxx"], 0, ""),
    ('{"LQ64F0FD13\\ud83d\\ude00 pxx":', [_A, "F0FD13\U0001F600 pxx"], 0, ""),
    ('{"LQ64F0FD13\\ud83d\\ude00 pxx":', [_A, "F0FD13\U0001F600 pxx"], 5, ""),
    ('{"pxx \\u00e9LQ64F0FD13":', [_A, "pxx éLQ64F0"], 0, ""),
    ('note {"pxx \\u00e9LQ64F0FD13":', [_A, "pxx éLQ64F0"], 0, ""),
]


def _group11(p):
    for r, (text, secrets, depth, path) in enumerate(_NAME_ROWS):
        p.case(11, r + 1, text, secrets, path=path, depth=depth, framed=True)


def _group12(p):
    index = 0
    for text, secrets, depth, path in _NAME_ROWS:
        if depth != 0 or path != "":
            continue
        reverse = list(reversed(secrets))
        p.case(12, index + 1, text, secrets, framed=False)
        p.case(12, index + 2, text, reverse, framed=True)
        p.case(12, index + 3, text, reverse, framed=False)
        index += 3


def _group13(p):
    p.case(13, 1, {"m": _NAME, "n": 2}, [_A, _B])
    p.case(13, 2, {"m": {"q": _NAME}}, [_A, _B])
    p.case(13, 3, [1, _NAME], [_A, _B])
    p.case(13, 4, [_NAME], [_B, _A], depth=5)
    p.case(13, 5, _js({"m": "note " + _NAME}), [_A, _B], depth=0)
    p.case(13, 6, _js(["note " + _NAME]), [_A, _B], depth=0)
    p.case(13, 7, _js({"m": "note " + _NAME}), [_A, _B], depth=5)
    p.case(13, 8, _js(["note " + _NAME]), [_A, _B], depth=5)
    p.case(13, 9, _js({"m": "note " + _NAME}), [_A, _B], framed=False)


def _group14(p):
    spellings = [("\\u00e9", "é"), ("\\\\", "\\"), ('\\"', '"'), ("\\n", "\n"), ("\\ud83d\\ude00", "\U0001F600"),
                 ("\\/", "/"), ("\\u0041", "A"), ("\\t", "\t")]
    index = 0
    for spelled, read in spellings:
        for where in ("tail", "head"):
            for lead in ("", "note ", "x: "):
                for opening, colon in (("{", ":"), ("{ ", " : "), ("{", ": ")):
                    index += 1
                    name = _A + spelled + " pxx" if where == "tail" else "pxx " + spelled + _A
                    longer = _A[4:] + read + " pxx" if where == "tail" else "pxx " + read + _A[:6]
                    text = lead + opening + '"' + name + '"' + colon
                    out = p.variants(text, [
                        ("v0", [_A, longer], 0, True),
                        ("v5", [_A, longer], 5, True),
                        ("v31", [_A, longer], 31, True),
                        ("rt", [longer, _A], 0, True),
                        ("rf", [longer, _A], 0, False),
                    ])
                    p.payload[p.key(14, index)] = {"in": text, "secrets": [_A, longer], "path": "", "depth": [0, 5, 31],
                                                   "framed": None, "out": out}


def _group15(p):
    rows = [
        ('"hello \\u00e9 world"', [], '"hello \\u00e9 world"'),
        ('""', [_A], '""'),
        ('"x LQ64F0FD13 y"', [_A], '"x <redacted> y"'),
        ('"x LQ64F0FD13\\u00e9 y"', [_A], '"x <redacted>é y"'),
        ('"a\\\\b \\"c\\" LQ64F0FD13"', [_A], '"a\\\\b \\"c\\" <redacted>"'),
        ('"\\ud83d\\ude00 LQ64F0FD13"', [_A], '"\U0001F600 <redacted>"'),
        ('"\\u004c\\u005164F0FD13 y"', [_A], '"<redacted> y"'),
        ('"LQ64F0FD13"', [_A], '"<redacted>"'),
        (_js('{"k": "LQ64F0FD13\\u00e9 pxx"}'), [_A], _js('{"k":"<redacted>é pxx"}')),
        (_js(_js({"note": "ok", "password": "pw123456789"})), [], _js(_js({"note": "ok", "password": "<redacted>"}))),
        ('"p\\u00e9 LQ64F0FD13"', [_A, "pé LQ64F0F"], '"<redacted>"'),
        ('"LQ64F0FD13\\ud83d\\ude00 pxx"', [_A, "F0FD13\U0001F600"], '"<redacted> pxx"'),
    ]
    for r, (text, secrets, expected) in enumerate(rows):
        p.case(15, 4 * r + 1, text, secrets, framed=True)
        p.case(15, 4 * r + 2, text, secrets, framed=False)
        p.case(15, 4 * r + 3, expected, secrets, framed=True)
        p.case(15, 4 * r + 4, expected, secrets, framed=False)


def _family_rows():
    mask = 0xFFFFFFFF
    state = [41871 & mask]

    def imul(a, b):
        return (a * b) & mask

    def draw():
        state[0] = (state[0] + 0x6D2B79F5) & mask
        t = state[0]
        t = imul(t ^ (t >> 15), t | 1)
        t = (t ^ ((t + imul(t ^ (t >> 7), t | 61)) & mask)) & mask
        return (t ^ (t >> 14)) & mask

    alnum = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

    def rnd(n, alphabet=alnum):
        s = ""
        for _ in range(n):
            s += alphabet[draw() % len(alphabet)]
        return s

    def shape(kind):
        if kind == "sk":
            return "sk-PLNT" + rnd(24)
        if kind == "skproj":
            return "sk-proj-PLNT" + rnd(24)
        if kind == "ghp":
            return "ghp_PLNT" + rnd(32)
        if kind == "akia":
            return "AKIAPLNT" + rnd(12, upper)
        if kind == "xoxb":
            head = "xoxb-" + rnd(6, "0123456789")
            return head + "-PLNT" + rnd(20)
        if kind == "jwt":
            a = "eyJPLNT" + rnd(10)
            b = ".eyJPLNT" + rnd(10)
            return a + b + ".PLNT" + rnd(12)
        if kind == "bearer":
            return "Bearer PLNT" + rnd(24)
        if kind == "pem":
            return "-----BEGIN PRIVATE KEY-----\nPLNT" + rnd(32) + "\n-----END PRIVATE KEY-----"
        raise ValueError(kind)

    shapes = ["sk", "skproj", "ghp", "akia", "xoxb", "jwt", "bearer", "pem"]
    relations = ["prefix", "suffix", "interior", "spanning", "adjacent", "nested"]
    targets = ["shape", "name", "value"]
    spellings = ["raw", "quoted", "escaped", "wsquoted", "object"]
    pairs = [("password", "eq"), ("api_key", "colon"), ("secret", "flag"), ("client_secret", "dq"), ("access_token", "json"),
             ("Authorization", "colon"), ("passwd", "dq"), ("x-api-key", "eq")]
    neighbours = ["", "é", "中", "\U0001F600", " ", " "]
    layouts = ["pair-shape", "shape-value", "shape-pair"]
    forms = {"eq": ("", "=", ""), "colon": ("", ": ", ""), "flag": ("--", " ", ""), "dq": ("", '="', '"'),
             "json": ('"', '": "', '"')}

    def pair_text(name, form, value):
        pre, mid, post = forms[form]
        n0 = len(pre)
        v0 = n0 + len(name) + len(mid)
        return pre + name + mid + value + post, [n0, n0 + len(name)], [v0, v0 + len(value)]

    def build(layout, name, form, kind, kind2, nb):
        pv = "PLNT" + rnd(12)
        s1 = shape(kind)
        s2 = shape(kind2)
        pt, ns, vs = pair_text(name, form, pv)
        parts = []

        def add(piece):
            start = sum(len(part) for part in parts)
            parts.append(piece)
            return start

        if layout == "pair-shape":
            add("n " + nb)
            p0 = add(pt)
            add("\\ " if form == "flag" else " ")
            a = add(s1)
            add(nb + " + ; ")
            b = add(s2)
            add(" ordinary update remains" + nb)
        elif layout == "shape-value":
            add("ordinary " + nb)
            a = add(s1)
            add(nb + " then ")
            p0 = add(pt)
            add(nb + " and ")
            b = add(s2)
            add(" remains")
        else:
            add(nb + "note ")
            a = add(s1)
            add(" " + nb)
            b = add(s2)
            add(" ; ")
            p0 = add(pt)
            add(nb + " ordinary text remains")
        t = list("".join(parts))
        return t, {"shape": [a, a + len(s1)], "shape2": [b, b + len(s2)], "name": [p0 + ns[0], p0 + ns[1]],
                   "value": [p0 + vs[0], p0 + vs[1]]}

    def pick(t, spans, rel, target, k):
        s0, s1 = spans[target]
        o = spans["shape2"] if target != "shape2" else spans["shape"]
        size = s1 - s0
        d = 1 + k % 3
        a = b = 0
        if rel == "prefix":
            a = s0 - (3 + d)
            b = s0 + max(1, min(size - 1, 4 + d))
        elif rel == "suffix":
            a = s1 - max(1, min(size - 1, 4 + d))
            b = s1 + 3 + d
        elif rel == "interior":
            a = s0 + 1 + d
            b = s1 - 1 - d
            if b - a < 8:
                a = s0 + 1
                b = s1 - 1
        elif rel == "spanning":
            if o[0] >= s1:
                a = s1 - max(1, min(size - 1, 3 + d))
                b = o[0] + 4 + d
            else:
                a = o[1] - (4 + d)
                b = s0 + max(1, min(size - 1, 3 + d))
        elif rel == "adjacent":
            if k % 2 == 0:
                a = s0 - 8 - d
                b = s0
            else:
                a = s1
                b = s1 + 8 + d
        elif rel == "nested":
            a = s0 - 2
            b = s0 + max(1, min(size - 1, 10 + d))
        a = max(0, a)
        b = min(len(t), b)
        if b - a < 8:
            if a == 0:
                b = min(len(t), 8)
            else:
                a = max(0, b - 8)
        return "".join(t[a:b]) if a < b else ""

    def nested_inner(v, k):
        c = list(v)
        return "".join(c[1 + k % 2:len(c) - 1]) if len(c) >= 10 else v

    def spell(t, spelling, k):
        if spelling == "raw":
            return t
        if spelling == "quoted":
            return _js(t)
        if spelling == "escaped":
            s = json.dumps(t, ensure_ascii=True).replace("/", "\\/")
            letters = []
            i = 1
            while i < len(s) - 1:
                if s[i] == "\\":
                    i += 6 if s[i + 1] == "u" else 2
                    continue
                if "A" <= s[i] <= "Z" or "a" <= s[i] <= "z":
                    letters.append(i)
                i += 1
            if letters:
                i = letters[(k * 7) % len(letters)]
                s = s[:i] + "\\u%04x" % ord(s[i]) + s[i + 1:]
            return s
        if spelling == "wsquoted":
            return "\r\n" + _js(t) + "  \t\r\n"
        if spelling == "object":
            return "{\"msg\": " + _js(t) + ", \"n\": 1}"
        raise ValueError(spelling)

    combos = [(r, g) for r in relations for g in targets]
    rows = []
    for count in range(1, 5):
        for ri in range(len(relations)):
            for target in targets:
                for si in range(len(shapes)):
                    for spelling in spellings:
                        for k in range(8):
                            rel, kind = relations[ri], shapes[si]
                            name, form = pairs[(k + si) % len(pairs)]
                            layout = layouts[(k + ri) % len(layouts)]
                            nb = neighbours[(k + si + ri) % len(neighbours)]
                            kind2 = shapes[(si + 1 + k) % len(shapes)]
                            if kind2 == kind:
                                kind2 = shapes[(si + 2) % len(shapes)]
                            t, spans = build(layout, name, form, kind, kind2, nb)
                            reg = []
                            first = pick(t, spans, rel, target, k)
                            reg.append(first)
                            j = combos.index((rel, target))
                            step = 1
                            while len(reg) < count:
                                if rel == "nested" and len(reg) == 1:
                                    v = nested_inner(first, k)
                                else:
                                    r2, g2 = combos[(j + step * 5 + k) % len(combos)]
                                    v = pick(t, spans, r2, g2, k + step)
                                step += 1
                                if v not in reg and len(v) >= 8:
                                    reg.append(v)
                                if step > 40:
                                    break
                            if spelling == "escaped" and k % 2 == 1:
                                last = json.dumps(reg[-1], ensure_ascii=True).replace("/", "\\/")[1:-1]
                                if last != reg[-1]:
                                    reg[-1] = last
                            rows.append((spell("".join(t), spelling, k), reg))
    return rows


def _group16(p):
    literal_in = "\"\\u006e \\u2003--secret PLNTgnc9WbGWyjj7\\\\ ghp_PLNT4bMjPSFe8aqp5Mex9UQPLgKwFHNmVAMR\\u2003 + ; AKIAPLNTNBCB3MDV4PMS ordinary update remains\\u2003\""
    literal_registered = ["VAMR  + ; AKIAP", "\\ ghp_PLNT", "n  --secre"]
    check = {}
    rows = []
    try:
        rows = _family_rows()
        check["count"] = len(rows)
        check["count_matches"] = len(rows) == 23040
        if len(rows) > 14496:
            generated_in, generated_registered = rows[14496]
            check["row_in"] = generated_in
            check["row_registered"] = generated_registered
            check["row_in_matches"] = generated_in == literal_in
            check["row_registered_matches"] = generated_registered == literal_registered
        else:
            check["row_in_matches"] = False
            check["row_registered_matches"] = False
    except Exception as error:
        check["error"] = _describe(error)
    p.payload[p.key(16, 1)] = {"in": None, "secrets": [], "path": "", "depth": 0, "framed": None, "out": check}
    for slot, row in enumerate((14488, 14496, 14504)):
        if len(rows) <= row:
            p.payload[p.key(16, 2 * slot + 2)] = {"in": None, "secrets": [], "path": "", "depth": 0, "framed": None,
                                                  "out": None, "row": row, "error": "row not generated"}
            continue
        text, registered = rows[row]
        p.case(16, 2 * slot + 2, text, registered, framed=True, extra={"row": row})
        p.case(16, 2 * slot + 3, text, registered, framed=False, extra={"row": row})


def _group17(p):
    compact = '{"a":"PLNTaaaa1111","b":"PLNTbbbb2222"}'
    compact_values = ['aaaa1111","b":"PL', '1111","b":"PLNTbbbb']
    spaced = '{"a": "PLNTaaaa1111", "b": "PLNTbbbb2222"}'
    spaced_values = ['aaaa1111", "b": "PL', '1111", "b": "PLNTbbbb']
    array = '["PLNTcccc3333","PLNTdddd4444"]'
    array_values = ['cccc3333","PLNT', '3333","PLNTdddd']
    changed = '{"password": "x1", "a": "PLNTaaaa1111", "b": "PLNTbbbb2222"}'
    rows = [
        (compact, compact_values, True),
        (compact, compact_values, False),
        (spaced, spaced_values, True),
        (array, array_values, True),
        (changed, compact_values, True),
        (changed, spaced_values, True),
        (compact, ["PLNTaaaa1111", 'aaaa1111","b":"PLNTbb'], True),
        (compact, ['aaaa1111","b', 'bbbb2222"}'], True),
    ]
    for r, (text, values, framed) in enumerate(rows):
        p.case(17, r + 1, text, values, framed=framed, charged=True)


def _group18(p):
    named, plain = "PLNTqzvwxb98765", "loremipsumdolor"
    escaped_named, escaped_plain = "abcd\\tPLNTqzvwxb98765", "abcd\\tloremipsumdolor"
    one = ["PLNTqzvwxb98765"]
    two = ["PLNTqzvwxb9", "qzvwxb98765"]
    rows = [
        ({named: "plain text"}, one),
        ({plain: "plain text"}, one),
        (_js({named: "plain text"}), one),
        (_js({plain: "plain text"}), one),
        ({named: "plain text"}, two),
        ({plain: "plain text"}, two),
        ({escaped_named: "plain text"}, one),
        ({escaped_plain: "plain text"}, one),
        (_js({escaped_named: "plain text"}), one),
        (_js({escaped_plain: "plain text"}), one),
    ]
    for r, (value, values) in enumerate(rows):
        p.case(18, r + 1, value, values, framed=True, charged=True)


GROUPS = [
    (1, _group01), (2, _group02), (3, _group03), (4, _group04), (5, _group05), (6, _group06), (7, _group07),
    (8, _group08), (9, _group09), (10, _group10), (11, _group11), (12, _group12), (13, _group13), (14, _group14),
    (15, _group15), (16, _group16), (17, _group17), (18, _group18),
]


def _encode(payload):
    text = json.dumps(payload, ensure_ascii=True, sort_keys=True, default=repr)
    return base64.b64encode(text.encode("ascii")).decode("ascii")


def _digest(value):
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=repr)
    return {"digest": "sha256", "sha256": hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
            "codepoints": len(text), "json": not isinstance(value, str), "head": text[:160], "tail": text[-160:]}


def _encode_within(payload):
    blob = _encode(payload)
    for field in ("in", "out"):
        while len(blob) > LIMIT:
            largest, size = None, 600
            for key, entry in payload.items():
                if field not in entry or field in entry.get("digested", ()):
                    continue
                length = len(json.dumps(entry[field], ensure_ascii=True, default=repr))
                if length > size:
                    largest, size = key, length
            if largest is None:
                break
            entry = payload[largest]
            entry[field] = _digest(entry[field])
            entry.setdefault("digested", []).append(field)
            blob = _encode(payload)
    return blob


def test_print_reference_outputs():
    """Prints reference outputs for a fixture review; not part of the suite."""
    printer = _Printer()
    try:
        printer.ref = _reference()
    except Exception as error:
        printer.payload["p00000"] = {"in": None, "secrets": [], "path": "", "depth": 0, "framed": None, "out": None,
                                     "error": _describe(error)}
    for group, build in GROUPS:
        try:
            build(printer)
        except Exception as error:
            printer.payload[printer.key(group, 0)] = {"in": None, "secrets": [], "path": "", "depth": 0, "framed": None,
                                                      "out": None, "error": _describe(error)}
    try:
        blob = _encode_within(printer.payload)
    except Exception as error:
        blob = base64.b64encode(json.dumps({"p00000": {"error": _describe(error)}}).encode("ascii")).decode("ascii")
    lines = [blob[i:i + WIDTH] for i in range(0, len(blob), WIDTH)]
    block = "\n".join(["REFPRINT-BEGIN"] + lines + ["REFPRINT-END"])
    print(block)
    pytest.fail(block, pytrace=False)
