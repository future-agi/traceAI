import { createHash } from "node:crypto";

/** A shorter text is read faster than it is looked up. */
const LONG_TEXT = 1024;
const KEPT = 1024;

/** Which long texts a read left exactly as they were, and what that read cost. The same text stands in several attributes of a span, and
 * each of them is read when the span starts, on each write, when it ends and at export. A digest is kept, never the text; the one
 * unused for longest goes first. */
export class UnchangedTexts<T> {
  private readonly kept = new Map<string, T>();
  /** The key of a long text. `rules` is everything besides the text that decides what its read returns. */
  key(text: string, ...rules: readonly unknown[]): string | undefined {
    if (text.length < LONG_TEXT) return undefined;
    // UTF-16, so that two different strings never give the same bytes (UTF-8 writes every lone surrogate alike).
    return createHash("sha256").update(JSON.stringify(rules)).update(text, "utf16le").digest("base64");
  }
  get(key: string): T | undefined {
    const found = this.kept.get(key);
    if (found !== undefined) { this.kept.delete(key); this.kept.set(key, found); }
    return found;
  }
  keep(key: string, value: T): void {
    if (this.kept.size >= KEPT) this.kept.delete(this.kept.keys().next().value!);
    this.kept.set(key, value);
  }
}
