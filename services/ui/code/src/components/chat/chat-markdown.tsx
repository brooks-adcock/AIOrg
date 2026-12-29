import { useMemo } from 'react'

type MarkdownBlock =
  | { type: 'p'; content: string }
  | { type: 'h1' | 'h2' | 'h3'; content: string }
  | { type: 'ul'; items: string[] }
  | { type: 'code'; content: string }

function parseMarkdownBlocks(source: string): MarkdownBlock[] {
  const lines = source.replace(/\r\n/g, '\n').split('\n')
  const blocks: MarkdownBlock[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i] ?? ''

    if (line.startsWith('```')) {
      i += 1
      const codeLines: string[] = []
      while (i < lines.length && !(lines[i] ?? '').startsWith('```')) {
        codeLines.push(lines[i] ?? '')
        i += 1
      }
      if (i < lines.length) i += 1
      blocks.push({ type: 'code', content: codeLines.join('\n') })
      continue
    }

    if (line.startsWith('### ')) {
      blocks.push({ type: 'h3', content: line.slice(4).trim() })
      i += 1
      continue
    }
    if (line.startsWith('## ')) {
      blocks.push({ type: 'h2', content: line.slice(3).trim() })
      i += 1
      continue
    }
    if (line.startsWith('# ')) {
      blocks.push({ type: 'h1', content: line.slice(2).trim() })
      i += 1
      continue
    }

    if (line.startsWith('- ') || line.startsWith('* ')) {
      const items: string[] = []
      while (
        i < lines.length &&
        ((lines[i] ?? '').startsWith('- ') || (lines[i] ?? '').startsWith('* '))
      ) {
        items.push((lines[i] ?? '').slice(2).trim())
        i += 1
      }
      blocks.push({ type: 'ul', items })
      continue
    }

    if (!line.trim()) {
      i += 1
      continue
    }

    const paraLines: string[] = [line]
    i += 1
    while (
      i < lines.length &&
      (lines[i] ?? '').trim() &&
      !(lines[i] ?? '').startsWith('#') &&
      !(lines[i] ?? '').startsWith('- ') &&
      !(lines[i] ?? '').startsWith('* ') &&
      !(lines[i] ?? '').startsWith('```')
    ) {
      paraLines.push(lines[i] ?? '')
      i += 1
    }
    blocks.push({ type: 'p', content: paraLines.join('\n') })
  }

  return blocks.length > 0 ? blocks : [{ type: 'p', content: source }]
}

function renderInline(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return (
        <strong key={idx} className="font-semibold">
          {part.slice(2, -2)}
        </strong>
      )
    }
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code
          key={idx}
          className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground"
        >
          {part.slice(1, -1)}
        </code>
      )
    }
    return <span key={idx}>{part}</span>
  })
}

export function SimpleMarkdown({ text }: { text: string }) {
  const blocks = useMemo(() => parseMarkdownBlocks(text), [text])

  return (
    <div className="space-y-2 text-sm leading-relaxed">
      {blocks.map((block, idx) => {
        if (block.type === 'code') {
          return (
            <pre
              key={idx}
              className="overflow-x-auto rounded-md border border-border bg-muted p-3 font-mono text-xs"
            >
              <code>{block.content}</code>
            </pre>
          )
        }
        if (block.type === 'h1') {
          return (
            <h3 key={idx} className="text-base font-semibold">
              {renderInline(block.content)}
            </h3>
          )
        }
        if (block.type === 'h2') {
          return (
            <h4 key={idx} className="text-sm font-semibold">
              {renderInline(block.content)}
            </h4>
          )
        }
        if (block.type === 'h3') {
          return (
            <h5 key={idx} className="text-sm font-medium">
              {renderInline(block.content)}
            </h5>
          )
        }
        if (block.type === 'ul') {
          return (
            <ul key={idx} className="list-disc space-y-1 pl-5">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx}>{renderInline(item)}</li>
              ))}
            </ul>
          )
        }
        return (
          <p key={idx} className="whitespace-pre-wrap">
            {renderInline(block.content)}
          </p>
        )
      })}
    </div>
  )
}
