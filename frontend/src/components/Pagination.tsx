import { ChevronLeft, ChevronRight } from 'lucide-react'

interface PaginationProps {
  total: number
  offset: number
  limit: number
  onPageChange: (offset: number) => void
}

export default function Pagination({ total, offset, limit, onPageChange }: PaginationProps) {
  const currentPage = Math.floor(offset / limit) + 1
  const totalPages = Math.ceil(total / limit)

  if (totalPages <= 1) return null

  const startItem = offset + 1
  const endItem = Math.min(offset + limit, total)

  // 生成最多 5 个页码按钮，当前页居中
  const pages: number[] = []
  const half = 2
  let start = Math.max(1, currentPage - half)
  let end = Math.min(totalPages, currentPage + half)
  if (end - start < 4) {
    if (start === 1) {
      end = Math.min(totalPages, start + 4)
    } else {
      start = Math.max(1, end - 4)
    }
  }
  for (let i = start; i <= end; i++) pages.push(i)

  return (
    <div className="flex items-center justify-between mt-4 px-4 py-3 bg-surface rounded-lg border border-border">
      <span className="text-sm text-text-muted">
        第 {startItem}-{endItem} 条，共 {total} 条
      </span>
      <div className="flex items-center gap-1">
        <button
          onClick={() => onPageChange(offset - limit)}
          disabled={currentPage <= 1}
          className="p-1.5 rounded-md text-text-muted hover:text-text hover:bg-surface-raised disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
          aria-label="上一页"
        >
          <ChevronLeft className="w-4 h-4" />
        </button>

        {pages[0] > 1 && (
          <>
            <button
              onClick={() => onPageChange(0)}
              className="px-3 py-1 text-sm rounded-md text-text-muted hover:text-text hover:bg-surface-raised transition-colors"
            >
              1
            </button>
            {pages[0] > 2 && <span className="px-1 text-text-dim text-xs">...</span>}
          </>
        )}

        {pages.map((page) => (
          <button
            key={page}
            onClick={() => onPageChange((page - 1) * limit)}
            className={`px-3 py-1 text-sm rounded-md transition-colors ${
              page === currentPage
                ? 'bg-brand-900 text-white font-medium'
                : 'text-text-muted hover:text-text hover:bg-surface-raised'
            }`}
          >
            {page}
          </button>
        ))}

        {pages[pages.length - 1] < totalPages && (
          <>
            {pages[pages.length - 1] < totalPages - 1 && <span className="px-1 text-text-dim text-xs">...</span>}
            <button
              onClick={() => onPageChange((totalPages - 1) * limit)}
              className="px-3 py-1 text-sm rounded-md text-text-muted hover:text-text hover:bg-surface-raised transition-colors"
            >
              {totalPages}
            </button>
          </>
        )}

        <button
          onClick={() => onPageChange(offset + limit)}
          disabled={currentPage >= totalPages}
          className="p-1.5 rounded-md text-text-muted hover:text-text hover:bg-surface-raised disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
          aria-label="下一页"
        >
          <ChevronRight className="w-4 h-4" />
        </button>
      </div>
    </div>
  )
}
