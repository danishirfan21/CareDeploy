"use client";

import Link from "next/link";
import { useSyncExternalStore } from "react";
import { Icon } from "@/components/icons";
import { StatusPage } from "@/components/status-page";
import { primaryBtn, secondaryBtn } from "@/components/ui";

const noop = () => () => {};

export default function NotFound() {
  // The 404 shell is rendered on the server without the visited URL, so the route is read from
  // the browser only (null during server render and hydration) to avoid a hydration mismatch.
  const path = useSyncExternalStore(
    noop,
    () => window.location.pathname,
    () => null,
  );
  return (
    <StatusPage
      testId="not-found"
      tone="neutral"
      pill="404"
      title="Page not found"
      chip={path ? <>Route: {path}</> : undefined}
      actions={
        <>
          <Link href="/" className={primaryBtn}>
            Return to home
          </Link>
          <Link href="/clinics" className={secondaryBtn}>
            <Icon name="clinics" className="h-4 w-4" />
            View clinics
          </Link>
          <Link href="/playground" className={secondaryBtn}>
            <Icon name="playground" className="h-4 w-4" />
            Open Playground
          </Link>
        </>
      }
    >
      The page you were looking for doesn&apos;t exist or has moved.
    </StatusPage>
  );
}
