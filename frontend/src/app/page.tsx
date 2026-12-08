import type { Metadata } from "next";

import { PageContainer } from "@/components/common";
import { NewProjectPanel } from "@/components/dashboard/new-project-panel";
import { RecentProjects } from "@/components/dashboard/recent-projects";

// The root layout's title template only applies to child segments, so the dashboard spells it out.
export const metadata: Metadata = { title: { absolute: "Dashboard · Clipper" } };

export default function DashboardPage() {
  return (
    <PageContainer className="mx-auto max-w-5xl space-y-10">
      <div className="space-y-6">
        <header className="space-y-1.5">
          <h1 className="text-2xl font-semibold tracking-tight sm:text-[28px]">Turn long videos into shorts</h1>
          <p className="max-w-2xl text-sm text-muted-foreground">
            Clipper finds the best moments, reframes them vertically and adds animated subtitles — all on your Mac.
          </p>
        </header>
        <NewProjectPanel />
      </div>
      <RecentProjects />
    </PageContainer>
  );
}
