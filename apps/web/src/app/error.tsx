"use client";

import Link from "next/link";
import { Icon } from "@/components/icons";
import { StatusPage } from "@/components/status-page";
import { primaryBtn, secondaryBtn } from "@/components/ui";

/** Catches an unexpected render error so one broken page does not blank the whole app. */
export default function ErrorPage({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  // Raw error text is for developers: it can expose internals, and users cannot act on it. In
  // production only the short reference code is shown, so a user can quote it in a report.
  const details =
    process.env.NODE_ENV === "production"
      ? ""
      : [error.digest && `Reference: ${error.digest}`, error.message]
          .filter(Boolean)
          .join(" · ");
  return (
    <StatusPage
      testId="error-state"
      tone="danger"
      pill="Error"
      title="Something went wrong"
      chip={error.digest ? <>Reference: {error.digest}</> : undefined}
      actions={
        <>
          <button type="button" onClick={reset} className={primaryBtn}>
            <Icon name="refresh" className="h-4 w-4" />
            Try again
          </button>
          <Link href="/" className={secondaryBtn}>
            Back to home
          </Link>
        </>
      }
      extra={
        details ? (
          <details className="rounded-xl bg-surface px-4 py-3 text-sm shadow-sm">
            <summary className="cursor-pointer select-none font-medium">
              Technical details
            </summary>
            <pre className="mt-3 overflow-x-auto whitespace-pre-wrap rounded-lg bg-surface-low p-3 font-mono text-xs text-muted">
              {details}
            </pre>
          </details>
        ) : undefined
      }
    >
      This page hit an unexpected error while loading. Nothing you saved has
      been changed.
    </StatusPage>
  );
}
