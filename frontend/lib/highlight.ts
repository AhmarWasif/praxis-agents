export interface Part {
  text: string;
  quoted: boolean;
}

/** Marks the exact quotes in a text. One that is not found is not marked:
 * guessing a place would be worse than showing none.
 */
export function highlight(text: string, quotes: string[]): Part[] {
  const ranges = quotes
    .flatMap((quote): [number, number][] => {
      // Line breaks may differ between a quote and its source.
      const words = quote.trim().split(/\s+/).filter(Boolean);
      if (!words.length) return [];
      const pattern = words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
      const found = new RegExp(pattern, "u").exec(text);
      return found ? [[found.index, found.index + found[0].length]] : [];
    })
    .sort((a, b) => a[0] - b[0]);
  const parts: Part[] = [];
  let at = 0;
  for (const [start, end] of ranges) {
    if (end <= at) continue;
    const from = Math.max(start, at);
    if (from > at) parts.push({ text: text.slice(at, from), quoted: false });
    parts.push({ text: text.slice(from, end), quoted: true });
    at = end;
  }
  if (at < text.length) parts.push({ text: text.slice(at), quoted: false });
  return parts;
}
