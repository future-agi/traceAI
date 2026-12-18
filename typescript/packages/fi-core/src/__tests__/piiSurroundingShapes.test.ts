import { redactPiiInString } from "../trace/trace-config/piiRedaction";

describe("PII redaction across surrounding text shapes", () => {
  const cards = [
    "4111111111111111",
    "4111 1111 1111 1111",
    "4111-1111-1111-1111",
    "3782 822463 10005",
    "4000 0000 0000 0000 006",
  ];
  const phones = [
    "212-555-0199",
    "(212) 555-0199",
    "+1 212-555-0199",
    "+1-212-555-0199",
    "+12125550199",
    "+44 20 7946 0958",
    "+44 (0) 20 7946 0958",
    "+44 7700 900077",
    "+91 98765 43210",
    "+33 1 42 68 53 00",
    "+49 (30) 1234-5678",
  ];
  const shapes: Array<[string, (v: string) => string]> = [
    ["bare", (v) => v],
    ["date_space", (v) => `2026-12-17 ${v}`],
    ["time_space", (v) => `14:30:00 ${v}`],
    ["short_nums", (v) => `qty 2 17 ${v} 99`],
    ["json_val", (v) => `{"val":"${v}"}`],
    ["json_esc_n", (v) => `{"val":"hi\\n${v}\\nbye"}`],
    ["json_esc_t", (v) => `{"val":"hi\\t${v}\\tbye"}`],
    ["url_query", (v) => `https://example.test/p?x=${v}&y=1`],
    ["url_pct20", (v) => `https://example.test/p?x=1%20${v}&y=1`],
    ["markdown", (v) => `Pay **${v}** or \`${v}\` now.`],
    ["parens_comma", (v) => `(${v}),`],
    ["colon_eq", (v) => `n:${v};k=${v}`],
    ["dash_wrap", (v) => `--${v}--`],
    ["slash_wrap", (v) => `/${v}/`],
    ["after_pipe", (v) => `|${v}|`],
  ];

  it("never leaves a Luhn-valid card number visible in any surrounding shape", () => {
    for (const card of cards) {
      const digits = card.replace(/\D/g, "");
      for (const [shapeName, wrap] of shapes) {
        const out = redactPiiInString(wrap(card));
        expect([shapeName, card, out.includes(card)]).toEqual([shapeName, card, false]);
        expect([shapeName, card, out.includes(digits)]).toEqual([shapeName, card, false]);
      }
    }
  });

  it("never leaves a US or international phone number visible in any surrounding shape", () => {
    for (const phone of phones) {
      for (const [shapeName, wrap] of shapes) {
        const out = redactPiiInString(wrap(phone));
        expect([shapeName, phone, out.includes(phone)]).toEqual([shapeName, phone, false]);
      }
    }
  });

  it("handles hostile non-matching international phone sequences in linear time", () => {
    const hostile = "+1 2 3 4 5 6 7 8 9 0 1 2 3 4 5x ".repeat(200);
    const nonMatch = "+1 2 3 4 5 6 7x ".repeat(200);
    const t0 = Date.now();
    redactPiiInString(hostile);
    const outNonMatch = redactPiiInString(nonMatch);
    const elapsedMs = Date.now() - t0;
    expect(outNonMatch).toBe(nonMatch);
    expect(elapsedMs).toBeLessThan(500);
  });
});
