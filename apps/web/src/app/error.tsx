"use client";

import { EmptyState } from "@/components/primitives";
import { primaryBtn } from "@/components/ui";

/** Catches an unexpected render error so one broken page does not blank the whole app. */
export default function ErrorPage({
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <div className="p-6">
      <EmptyState
        testId="error-state"
        title="Something went wrong"
        action={
          <button type="button" onClick={reset} className={primaryBtn}>
            Try again
          </button>
        }
      >
        This page hit an unexpected error. Your data is unchanged. Try again, or
        go back to another page.
      </EmptyState>
    </div>
  );
}
