import type { Metadata } from "next";

import { PageContainer } from "@/components/common";
import { Hero } from "@/components/dashboard/hero";
import { NewProjectPanel } from "@/components/dashboard/new-project-panel";
import { RecentProjects } from "@/components/dashboard/recent-projects";

export const metadata: Metadata = { title: { absolute: "Home · Clipper" } };

export default function DashboardPage() {
  return (
    <PageContainer className="pt-0 md:pt-0">
      <section className="mx-auto max-w-[740px] pt-12 pb-12 sm:pt-16 sm:pb-16 lg:pt-20">
        <Hero />
        <NewProjectPanel />
      </section>
      <RecentProjects />
    </PageContainer>
  );
}
