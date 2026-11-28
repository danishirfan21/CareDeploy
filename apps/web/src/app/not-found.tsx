import Link from "next/link";
import { EmptyState } from "@/components/primitives";
import { primaryBtn } from "@/components/ui";

export default function NotFound() {
  return (
    <div className="p-6">
      <EmptyState
        testId="not-found"
        title="Page not found"
        action={
          <Link href="/" className={primaryBtn}>
            Go to home
          </Link>
        }
      >
        That page does not exist.
      </EmptyState>
    </div>
  );
}
