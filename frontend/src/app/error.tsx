"use client";

import Link from "next/link";
import { useEffect } from "react";

import { ErrorState, PageContainer } from "@/components/common";
import { Button } from "@/components/ui/button";

export default function RouteError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <PageContainer className="flex min-h-[70svh] items-center justify-center">
      <ErrorState error={error} onRetry={retry} className="w-full max-w-lg">
        <Button variant="ghost" asChild>
          <Link href="/">Go to dashboard</Link>
        </Button>
      </ErrorState>
    </PageContainer>
  );
}
