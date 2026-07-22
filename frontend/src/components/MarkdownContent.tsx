import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

interface MarkdownContentProps {
  content: string
}

export default function MarkdownContent({ content }: MarkdownContentProps) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        h2: ({ children }) => (
          <h2 className="text-base font-semibold text-text mt-5 mb-3 pb-2 border-b border-border tracking-tight">
            {children}
          </h2>
        ),
        h3: ({ children }) => (
          <h3 className="text-sm font-semibold text-text mt-4 mb-2 tracking-tight">
            {children}
          </h3>
        ),
        p: ({ children }) => (
          <p className="text-sm leading-relaxed text-text mb-3">
            {children}
          </p>
        ),
        ul: ({ children }) => (
          <ul className="list-disc list-inside text-sm leading-relaxed text-text mb-3 space-y-1 pl-1">
            {children}
          </ul>
        ),
        ol: ({ children }) => (
          <ol className="list-decimal list-inside text-sm leading-relaxed text-text mb-3 space-y-1 pl-1">
            {children}
          </ol>
        ),
        li: ({ children }) => (
          <li className="marker:text-text-muted">
            {children}
          </li>
        ),
        code: ({ children, className }) => {
          const isInline = !className
          if (isInline) {
            return (
              <code className="px-1.5 py-0.5 bg-surface-raised border border-border rounded text-xs font-mono text-text">
                {children}
              </code>
            )
          }
          return (
            <code className="text-xs font-mono text-text">
              {children}
            </code>
          )
        },
        pre: ({ children }) => (
          <pre className="bg-bg border border-border rounded-md p-3 overflow-x-auto mb-4">
            {children}
          </pre>
        ),
        table: ({ children }) => (
          <div className="panel rounded-lg overflow-hidden mb-4">
            <table className="w-full text-sm">
              {children}
            </table>
          </div>
        ),
        thead: ({ children }) => (
          <thead className="bg-bg border-b border-border">
            {children}
          </thead>
        ),
        tbody: ({ children }) => (
          <tbody className="divide-y divide-border">
            {children}
          </tbody>
        ),
        tr: ({ children }) => (
          <tr className="hover:bg-surface-raised transition-colors">
            {children}
          </tr>
        ),
        th: ({ children }) => (
          <th className="px-4 py-3 text-left text-[10px] font-mono uppercase tracking-widest text-text-muted">
            {children}
          </th>
        ),
        td: ({ children }) => (
          <td className="px-4 py-3 text-sm text-text">
            {children}
          </td>
        ),
        blockquote: ({ children }) => (
          <blockquote className="border-l-2 border-brand-900 pl-3 py-1 my-3 bg-surface-raised text-sm text-text-muted italic">
            {children}
          </blockquote>
        ),
        strong: ({ children }) => (
          <strong className="font-semibold text-text">
            {children}
          </strong>
        ),
        hr: () => (
          <hr className="border-border my-4" />
        ),
      }}
    >
      {content}
    </ReactMarkdown>
  )
}
