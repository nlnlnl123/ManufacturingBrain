import { useState, useRef, useEffect, useMemo } from 'react'
import { ChevronDown, X, Check } from 'lucide-react'

interface SelectOption {
  value: string
  label: string
  sublabel?: string
}

interface SingleSelectProps {
  value: string
  onChange: (val: string) => void
  options: SelectOption[]
  placeholder?: string
  loading?: boolean
  disabled?: boolean
  searchable?: boolean
}

export function SingleSelect({
  value,
  onChange,
  options,
  placeholder = '请选择',
  loading = false,
  disabled = false,
  searchable = true,
}: SingleSelectProps) {
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const wrapperRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  const filtered = useMemo(() => {
    if (!search) return options
    const q = search.toLowerCase()
    return options.filter(
      (o) =>
        o.label.toLowerCase().includes(q) ||
        o.value.toLowerCase().includes(q) ||
        o.sublabel?.toLowerCase().includes(q),
    )
  }, [options, search])

  const selected = options.find((o) => o.value === value)

  useEffect(() => {
    const handleClick = (e: MouseEvent) => {
      if (wrapperRef.current && !wrapperRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  useEffect(() => {
    if (open && searchable && inputRef.current) {
      inputRef.current.focus()
    }
  }, [open, searchable])

  const handleSelect = (val: string) => {
    onChange(val)
    setOpen(false)
    setSearch('')
  }

  return (
    <div className="relative" ref={wrapperRef}>
      <button
        type="button"
        onClick={() => !disabled && setOpen(!open)}
        disabled={disabled}
        className={`input-text w-full text-left flex items-center justify-between gap-2 ${
          disabled ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'
        }`}
      >
        <span className={`truncate ${selected ? 'text-text' : 'text-text-muted'}`}>
          {loading ? '加载中...' : selected ? selected.label : placeholder}
        </span>
        <ChevronDown
          className={`w-4 h-4 text-text-muted flex-shrink-0 transition-transform ${
            open ? 'rotate-180' : ''
          }`}
        />
      </button>

      {open && (
        <div className="absolute top-full left-0 right-0 mt-1 bg-white border border-border rounded-md shadow-lg z-50 max-h-60 overflow-hidden flex flex-col">
          {searchable && (
            <div className="p-2 border-b border-border">
              <input
                ref={inputRef}
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索..."
                className="input-text w-full text-xs font-mono"
              />
            </div>
          )}
          <div className="overflow-y-auto flex-1">
            {filtered.length === 0 ? (
              <div className="px-3 py-4 text-xs text-text-muted text-center">无匹配项</div>
            ) : (
              filtered.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => handleSelect(opt.value)}
                  className={`w-full px-3 py-2 text-left text-sm hover:bg-brand-50 transition-colors flex items-center justify-between gap-2 ${
                    opt.value === value ? 'bg-brand-50 text-brand-700' : 'text-text'
                  }`}
                >
                  <div className="min-w-0 flex-1">
                    <div className="font-medium truncate">{opt.label}</div>
                    {opt.sublabel && (
                      <div className="text-[11px] text-text-muted truncate">{opt.sublabel}</div>
                    )}
                  </div>
                  {opt.value === value && <Check className="w-4 h-4 text-brand-600 flex-shrink-0" />}
                </button>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  )
}

interface MultiSelectProps {
  value: string[]
  onChange: (vals: string[]) => void
  options: SelectOption[]
  placeholder?: string
  loading?: boolean
  disabled?: boolean
}

export function MultiSelect({
  value,
  onChange,
  options,
  placeholder = '请选择',
  loading = false,
  disabled = false,
}: MultiSelectProps) {
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const wrapperRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  const filtered = useMemo(() => {
    if (!search) return options
    const q = search.toLowerCase()
    return options.filter(
      (o) =>
        o.label.toLowerCase().includes(q) ||
        o.value.toLowerCase().includes(q) ||
        o.sublabel?.toLowerCase().includes(q),
    )
  }, [options, search])

  useEffect(() => {
    const handleClick = (e: MouseEvent) => {
      if (wrapperRef.current && !wrapperRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  useEffect(() => {
    if (open && inputRef.current) {
      inputRef.current.focus()
    }
  }, [open])

  const toggle = (val: string) => {
    if (value.includes(val)) {
      onChange(value.filter((v) => v !== val))
    } else {
      onChange([...value, val])
    }
  }

  const remove = (val: string, e: React.MouseEvent) => {
    e.stopPropagation()
    onChange(value.filter((v) => v !== val))
  }

  const selectedOptions = options.filter((o) => value.includes(o.value))

  return (
    <div className="relative" ref={wrapperRef}>
      <button
        type="button"
        onClick={() => !disabled && setOpen(!open)}
        disabled={disabled}
        className={`input-text w-full text-left min-h-[38px] flex items-center justify-between gap-2 ${
          disabled ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'
        }`}
      >
        <div className="flex flex-wrap gap-1 flex-1 min-w-0">
          {loading ? (
            <span className="text-text-muted text-sm">加载中...</span>
          ) : selectedOptions.length === 0 ? (
            <span className="text-text-muted text-sm">{placeholder}</span>
          ) : (
            selectedOptions.map((opt) => (
              <span
                key={opt.value}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 bg-brand-100 text-brand-700 rounded text-xs font-mono max-w-full"
              >
                <span className="truncate">{opt.label}</span>
                <X
                  className="w-3 h-3 cursor-pointer hover:text-brand-900 flex-shrink-0"
                  onClick={(e) => remove(opt.value, e)}
                />
              </span>
            ))
          )}
        </div>
        <ChevronDown
          className={`w-4 h-4 text-text-muted flex-shrink-0 transition-transform ${
            open ? 'rotate-180' : ''
          }`}
        />
      </button>

      {open && (
        <div className="absolute top-full left-0 right-0 mt-1 bg-white border border-border rounded-md shadow-lg z-50 max-h-60 overflow-hidden flex flex-col">
          <div className="p-2 border-b border-border">
            <input
              ref={inputRef}
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索..."
              className="input-text w-full text-xs font-mono"
            />
          </div>
          <div className="overflow-y-auto flex-1">
            {filtered.length === 0 ? (
              <div className="px-3 py-4 text-xs text-text-muted text-center">无匹配项</div>
            ) : (
              filtered.map((opt) => {
                const checked = value.includes(opt.value)
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => toggle(opt.value)}
                    className={`w-full px-3 py-2 text-left text-sm hover:bg-brand-50 transition-colors flex items-center gap-2 ${
                      checked ? 'bg-brand-50 text-brand-700' : 'text-text'
                    }`}
                  >
                    <div
                      className={`w-4 h-4 rounded border flex items-center justify-center flex-shrink-0 ${
                        checked
                          ? 'bg-brand-600 border-brand-600'
                          : 'border-border bg-white'
                      }`}
                    >
                      {checked && <Check className="w-3 h-3 text-white" />}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="font-medium truncate">{opt.label}</div>
                      {opt.sublabel && (
                        <div className="text-[11px] text-text-muted truncate">{opt.sublabel}</div>
                      )}
                    </div>
                  </button>
                )
              })
            )}
          </div>
        </div>
      )}
    </div>
  )
}
