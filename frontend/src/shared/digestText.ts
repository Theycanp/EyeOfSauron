export type TextPart = { text: string } | { cites: number }
export interface TextBlock { kind: 'lead' | 'point' | 'text'; title: string | null; parts: TextPart[] }

/** Splits "……[2][4]" so that every number can be tapped; numbers without an entry stay text. */
export function citedText(text: string, entries: number): TextPart[] {
  const parts: TextPart[] = []
  let rest = 0
  for (const match of text.matchAll(/\s*\[(\d{1,3}(?:\s*[,，、]\s*\d{1,3})*)\]/g)) {
    const numbers = (match[1] || '').split(/[,，、]/).map(Number)
    if (!numbers.every((number) => number >= 1 && number <= entries)) continue
    if (match.index > rest) parts.push({ text: text.slice(rest, match.index) })
    parts.push(...numbers.map((cites) => ({ cites })))
    rest = match.index + match[0].length
  }
  if (rest < text.length) parts.push({ text: text.slice(rest) })
  return parts
}

/** A summary by the AI is a lead sentence and one line per point, 【小标题】正文 [1][3]; older ones are free prose. */
export function digestBlocks(summary: string, entries: number): TextBlock[] {
  const lines = summary.split(/\n+/).map((line) => line.trim()).filter(Boolean)
  const blocks = lines.map((line): TextBlock => {
    const [lead = '', title] = /^【([^】]{1,40})】\s*/.exec(line) || []
    return { kind: title ? 'point' : 'text', title: title || null, parts: citedText(line.slice(lead.length), entries) }
  })
  if (blocks[0]?.kind === 'text' && blocks[1]?.kind === 'point') blocks[0].kind = 'lead'
  return blocks
}
