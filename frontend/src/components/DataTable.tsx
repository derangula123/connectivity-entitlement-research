
    
  
import React, { useState } from 'react';
import { Search, ChevronDown, ChevronUp } from 'lucide-react';

export interface Column<T> {
  key: string;
  header: string;
  render?: (item: T) => React.ReactNode;
  sortable?: boolean;
  className?: string;
}

interface DataTableProps<T> {
  data: T[];
  columns: Column<T>[];
  keyExtractor: (item: T, index?: number) => string | number;
  searchPlaceholder?: string;
  searchFilter?: (item: T, query: string) => boolean;
  emptyMessage?: string;
  maxRows?: number;
  paginate?: boolean;
}

export function DataTable<T>({
  data,
  columns,
  keyExtractor,
  searchPlaceholder = 'Filter records...',
  searchFilter,
  emptyMessage = 'No records found',
  maxRows = 50,
  paginate = false,
}: DataTableProps<T>) {
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [sortKey, setSortKey] = useState<string | null>(null);
  const [sortAsc, setSortAsc] = useState<boolean>(true);

  let filtered = data;
  if (search.trim() && searchFilter) {
    filtered = filtered.filter((item) => searchFilter(item, search.trim().toLowerCase()));
  }

  if (sortKey) {
    filtered = [...filtered].sort((a: any, b: any) => {
      const valA = a[sortKey];
      const valB = b[sortKey];
      if (valA === valB) return 0;
      if (valA === null || valA === undefined) return 1;
      if (valB === null || valB === undefined) return -1;
      return sortAsc ? (valA > valB ? 1 : -1) : valA < valB ? 1 : -1;
    });
  }

  const pageCount = Math.max(1, Math.ceil(filtered.length / maxRows));
  const currentPage = paginate ? Math.min(page, pageCount) : 1;
  const startIndex = paginate ? (currentPage - 1) * maxRows : 0;
  const displayed = filtered.slice(startIndex, startIndex + maxRows);

  const handleSort = (key: string, sortable?: boolean) => {
    if (!sortable) return;
    setPage(1);
    if (sortKey === key) {
      setSortAsc(!sortAsc);
    } else {
      setSortKey(key);
      setSortAsc(true);
    }
  };

  return (
    <div className="space-y-3">
      {searchFilter && (
        <div className="relative max-w-sm">
          <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            placeholder={searchPlaceholder}
            className="w-full pl-9 pr-3 py-1.5 bg-slate-900 border border-slate-800 rounded-lg text-xs text-slate-200 placeholder:text-slate-500 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
          />
        </div>
      )}

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/60 shadow-inner">
        <table className="w-full text-left text-xs text-slate-300">
          <thead className="bg-slate-900/90 uppercase font-mono text-[11px] text-slate-400 border-b border-slate-800">
            <tr>
              {columns.map((col) => (
                <th
                  key={col.key}
                  onClick={() => handleSort(col.key, col.sortable)}
                  className={`py-3 px-4 font-semibold tracking-wider ${
                    col.sortable ? 'cursor-pointer select-none hover:text-white' : ''
                  } ${col.className || ''}`}
                >
                  <div className="flex items-center gap-1.5">
                    <span>{col.header}</span>
                    {col.sortable && sortKey === col.key && (
                      sortAsc ? <ChevronUp className="w-3.5 h-3.5 text-brand-400" /> : <ChevronDown className="w-3.5 h-3.5 text-brand-400" />
                    )}
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-900/80">
            {displayed.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="py-8 text-center text-slate-500 italic">
                  {emptyMessage}
                </td>
              </tr>
            ) : (
              displayed.map((item, idx) => (
                <tr
                  key={keyExtractor(item, idx)}
                  className="hover:bg-slate-900/50 transition-colors group"
                >
                  {columns.map((col) => (
                    <td key={col.key} className={`py-3 px-4 ${col.className || ''}`}>
                      {col.render ? col.render(item) : String((item as any)[col.key] ?? '')}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <div className="flex items-center justify-between text-[11px] text-slate-500 px-1 font-mono">
        <span>
          {paginate && filtered.length > 0
            ? `Showing ${startIndex + 1}–${startIndex + displayed.length} of ${filtered.length} entries`
            : `Showing ${displayed.length} of ${filtered.length} entries`}
        </span>
        {paginate && pageCount > 1 ? (
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => setPage(1)} disabled={currentPage === 1} className="px-2 py-1 rounded border border-slate-700 disabled:opacity-40">First</button>
            <button type="button" onClick={() => setPage(Math.max(1, currentPage - 1))} disabled={currentPage === 1} className="px-2 py-1 rounded border border-slate-700 disabled:opacity-40">Previous</button>
            <span>Page {currentPage} of {pageCount}</span>
            <button type="button" onClick={() => setPage(Math.min(pageCount, currentPage + 1))} disabled={currentPage === pageCount} className="px-2 py-1 rounded border border-slate-700 disabled:opacity-40">Next</button>
            <button type="button" onClick={() => setPage(pageCount)} disabled={currentPage === pageCount} className="px-2 py-1 rounded border border-slate-700 disabled:opacity-40">Last</button>
          </div>
        ) : !paginate && filtered.length > maxRows ? (
          <span>(capped at {maxRows} items for render performance)</span>
        ) : null}
      </div>
    </div>
  );
}

