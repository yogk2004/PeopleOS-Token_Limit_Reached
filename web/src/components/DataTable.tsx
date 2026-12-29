import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "../lib/cn";
import { useMediaQuery } from "../lib/useMediaQuery";
import { EmptyState } from "./EmptyState";

export interface Column<T> {
  key: string;
  header: ReactNode;
  render: (row: T) => ReactNode;
  align?: "left" | "right";
  width?: string;
  mono?: boolean;
  /** keep the cell on one line (dates, ids) */
  nowrap?: boolean;
}

export interface DataTableProps<T> {
  columns: Array<Column<T>>;
  rows: T[];
  rowKey: (row: T) => string;
  onRowClick?: (row: T) => void;
  empty?: ReactNode;
  loading?: boolean;
  dense?: boolean;
  caption?: string;
}

/**
 * A table whose header sticks to the top of the scrolling content pane. When the table is wider
 * than its box it scrolls sideways inside its own wrapper instead of widening the page; the wrapper
 * only becomes a scroll container in that case, because a scroll container would otherwise capture
 * the sticky header. Under 640 px every row becomes a card: the first column as its title, the
 * others as label and value pairs.
 */
export function DataTable<T>({ columns, rows, rowKey, onRowClick, empty, loading, dense, caption }: DataTableProps<T>) {
  const wrap = useRef<HTMLDivElement>(null);
  const [wide, setWide] = useState(false);
  const stack = useMediaQuery("(max-width: 639px)");
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const check = () => setWide(el.scrollWidth > el.clientWidth + 1);
    check();
    const ro = new ResizeObserver(check);
    ro.observe(el);
    if (el.firstElementChild) ro.observe(el.firstElementChild);
    return () => ro.disconnect();
  }, [rows, columns, loading]);
  if (loading) {
    return (
      <div className="flex flex-col gap-2 p-2" aria-busy>
        {Array.from({ length: 5 }).map((_, i) => (
          <div key={i} className="skeleton h-9" />
        ))}
      </div>
    );
  }
  if (!rows.length) return <>{empty ?? <EmptyState title="Nothing here yet" />}</>;
  if (stack) {
    const [first, ...rest] = columns;
    return (
      <ul className="divide-y divide-line" aria-label={caption} data-testid="stacked-rows">
        {rows.map((row) => (
          <li
            key={rowKey(row)}
            role={onRowClick ? "button" : undefined}
            tabIndex={onRowClick ? 0 : undefined}
            onClick={onRowClick ? () => onRowClick(row) : undefined}
            onKeyDown={onRowClick ? (e) => { if (e.key === "Enter") onRowClick(row); } : undefined}
            className={cn("flex min-w-0 flex-col gap-1.5 px-4 py-3", onRowClick && "cursor-pointer hover:bg-surface-2 focus:bg-surface-2 focus:outline-none")}
          >
            <div className={cn("min-w-0 break-words text-sm font-semibold text-ink", first.mono && "num")}>{first.render(row)}</div>
            <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
              {rest.map((c) => (
                <Fragment key={c.key}>
                  <dt className="pt-0.5 text-[10px] font-semibold uppercase tracking-wider text-ink-3">{c.header}</dt>
                  <dd className={cn("min-w-0 break-words text-ink-2", c.mono && "num")}>{c.render(row)}</dd>
                </Fragment>
              ))}
            </dl>
          </li>
        ))}
      </ul>
    );
  }
  return (
    <div ref={wrap} className={cn("w-full", wide ? "overflow-x-auto" : "overflow-visible")}>
      <table className="w-full border-collapse text-sm">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr className="text-left text-xs uppercase tracking-wider text-ink-3">
            {columns.map((c) => (
              <th key={c.key} scope="col" style={{ width: c.width }} className={cn("sticky top-0 z-[1] whitespace-nowrap border-b border-line bg-surface px-3 py-2 font-semibold", c.align === "right" && "text-right")}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={rowKey(row)}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              tabIndex={onRowClick ? 0 : undefined}
              onKeyDown={onRowClick ? (e) => { if (e.key === "Enter") onRowClick(row); } : undefined}
              className={cn("border-b border-line last:border-b-0", onRowClick && "cursor-pointer hover:bg-surface-2 focus:bg-surface-2 focus:outline-none")}
            >
              {columns.map((c) => (
                <td key={c.key} className={cn("px-3 align-middle", dense ? "py-1.5" : "py-2.5", c.align === "right" && "text-right", c.mono && "num", c.nowrap && "whitespace-nowrap")}>
                  {c.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
