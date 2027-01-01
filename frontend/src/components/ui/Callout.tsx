import { CircleAlert, CircleCheck, Info, TriangleAlert, X } from "./icons";
import type { ReactNode } from "react";
import { cx } from "./cx";
import { IconButton } from "./Button";
import { themed } from "./themed";

export type CalloutTone = "info" | "warning" | "error" | "success";

const toneClass: Record<CalloutTone, string> = {
  info: "border-rule-strong bg-surface-sunken [&>svg]:text-ink-muted",
  warning: "border-warning/50 bg-warning-soft [&>svg]:text-warning",
  error: "border-error/50 bg-error-soft [&>svg]:text-error",
  success: "border-gain/40 bg-gain-soft [&>svg]:text-gain",
};

const toneIcon: Record<CalloutTone, ReactNode> = {
  info: <Info aria-hidden />,
  warning: <TriangleAlert aria-hidden />,
  error: <CircleAlert aria-hidden />,
  success: <CircleCheck aria-hidden />,
};

export interface CalloutProps {
  tone?: CalloutTone;
  title?: ReactNode;
  children?: ReactNode;
  /** A button or link on the right that fixes what the callout is about. */
  action?: ReactNode;
  /** Draws an ✕ at the top right that calls this. */
  onDismiss?: () => void;
  className?: string;
  /** Overrides the role; errors are "alert" by default. Use "status" for a result to announce politely. */
  role?: string;
}

/*
 * A note about the whole view: missing costs, a stale feed, a failed import. The icon carries
 * the tone as well as the colour. Errors are announced; the rest are read in page order.
 */
function OwnCallout({ tone = "info", title, children, action, onDismiss, className, role }: CalloutProps) {
  return (
    <div
      role={role ?? (tone === "error" ? "alert" : undefined)}
      className={cx(
        "flex items-start gap-2.5 rounded-box border px-3 py-2.5 text-base text-ink [&>svg]:mt-0.5 [&>svg]:size-4 [&>svg]:shrink-0",
        toneClass[tone],
        className,
      )}
    >
      {toneIcon[tone]}
      <div className="min-w-0 flex-1">
        {title && <div className="font-semibold">{title}</div>}
        {children && <div className={title ? "mt-0.5 text-ink-muted" : undefined}>{children}</div>}
      </div>
      {action && <div className="shrink-0 self-center">{action}</div>}
      {onDismiss && (
        // One line tall, so the taller button centres on the first line without pushing the text down.
        <div className="flex h-lh shrink-0 items-center">
          <IconButton label="Dismiss message" size="sm" onClick={onDismiss}>
            <X />
          </IconButton>
        </div>
      )}
    </div>
  );
}

export const Callout = themed("Callout", OwnCallout);
