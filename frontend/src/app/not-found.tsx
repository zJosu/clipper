import { SearchX } from "lucide-react";
import Link from "next/link";

import { EmptyState, PageContainer } from "@/components/common";
import { Button } from "@/components/ui/button";

export default function NotFound() {
  return (
    <PageContainer className="flex min-h-[70svh] items-center justify-center">
      <EmptyState
        icon={SearchX}
        title="Page not found"
        description="The page you are looking for does not exist or was moved."
        variant="plain"
      >
        <Button asChild>
          <Link href="/">Go to dashboard</Link>
        </Button>
      </EmptyState>
    </PageContainer>
  );
}
