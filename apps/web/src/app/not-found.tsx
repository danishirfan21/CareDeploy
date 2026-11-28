"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Icon } from "@/components/icons";
import { StatusPage } from "@/components/status-page";
import { primaryBtn, secondaryBtn } from "@/components/ui";

export default function NotFound() {
  const path = usePathname();
  return (
    <StatusPage
      testId="not-found"
      tone="neutral"
      pill="404 · Not found"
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
