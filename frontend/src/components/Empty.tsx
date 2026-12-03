import type { ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

/** An empty state: nothing to show yet, and why. */
export function Empty({
  title,
  children,
  icon = "hourglass_empty",
}: {
  title: string;
  children?: ReactNode;
  icon?: IconName;
}) {
  return (
    <section className="bg-surface-container-low border border-outline-variant rounded-lg p-section flex flex-col items-center text-center gap-gutter-md">
      <div className="w-10 h-10 rounded bg-surface-container-high border border-outline-variant flex items-center justify-center text-primary">
        <Icon name={icon} className="text-[20px]" />
      </div>
      <h2 className="font-headline text-headline-md text-on-surface">{title}</h2>
      {children && (
        <div className="font-body text-body-md text-on-surface-variant max-w-prose">{children}</div>
      )}
    </section>
  );
}
