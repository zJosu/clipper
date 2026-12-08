import type { Metadata } from "next";

import { PageContainer, PageHeader } from "@/components/common";
import { SettingsView } from "@/components/settings/settings-view";

export const metadata: Metadata = { title: "Settings" };

export default function SettingsPage() {
  return (
    <PageContainer>
      <PageHeader title="Settings" description="Default generation settings, local models and system status." />
      <SettingsView />
    </PageContainer>
  );
}
