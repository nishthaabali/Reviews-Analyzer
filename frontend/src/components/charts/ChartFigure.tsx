import { type ReactNode, useId, useState } from "react";

import { Icon } from "../Icon";

export interface ChartTable {
  caption: string;
  columns: string[];
  rows: { key: string; cells: ReactNode[] }[];
}

/**
 * A chart with its text equivalent (implementation-plan.md F7): "Show data table" reveals the
 * same figures as a table. Screen readers always have the table; the drawing is decorative
 * apart from its links.
 */
export function ChartFigure({
  table,
  children,
  className = "",
}: {
  table: ChartTable;
  children: ReactNode;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <figure className={`flex flex-col gap-gutter-sm ${className}`}>
      {children}
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
        className="self-start inline-flex items-center gap-gutter-xs font-label text-label-sm text-outline hover:text-primary cursor-pointer print:hidden"
      >
        <Icon name="table_chart" className="text-[14px]" />
        {open ? "Hide data table" : "Show data table"}
      </button>
      <div id={id} className={open ? "w-full overflow-x-auto" : "sr-only"}>
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">{table.caption}</caption>
          <thead className="bg-surface-container-high border-b border-outline-variant">
            <tr>
              {table.columns.map((c) => (
                <th
                  key={c}
                  scope="col"
                  className="px-gutter-md py-gutter-sm font-label text-label-md text-on-surface-variant"
                >
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-outline-variant">
            {table.rows.map((r) => (
              <tr key={r.key}>
                {r.cells.map((cell, i) => (
                  <td
                    key={i}
                    className="px-gutter-md py-gutter-xs font-mono text-mono-sm text-on-surface tabular-nums"
                  >
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
