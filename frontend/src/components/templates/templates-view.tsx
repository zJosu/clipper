"use client";

import { MoreHorizontal, Palette, Pencil, Plus, Star, Trash2 } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { CardGridSkeleton, EmptyState, ErrorState, PageContainer, PageHeader } from "@/components/common";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAssets, useDeleteTemplate, useFonts, useTemplates, useUpdateTemplate } from "@/lib/api/hooks";
import type { BrandTemplateRead } from "@/lib/api/types";

import { templateFeatures, toWrite } from "./template-model";
import { TemplateFontFaces, TemplatePreview } from "./template-preview";

/** /templates — list, set default, delete; create/edit open the editor routes. */
export function TemplatesView() {
  const templates = useTemplates();
  const assets = useAssets();
  const fontsQ = useFonts();
  const fonts = useMemo(() => fontsQ.data ?? [], [fontsQ.data]);
  const update = useUpdateTemplate();
  const del = useDeleteTemplate();
  const [toDelete, setToDelete] = useState<BrandTemplateRead | null>(null);

  const setDefault = (t: BrandTemplateRead, value: boolean) =>
    update.mutate(
      { id: t.id, body: { ...toWrite(t), is_default: value } },
      { onSuccess: () => toast.success(value ? `“${t.name}” is now the default template` : "Default template cleared") },
    );

  const newButton = (
    <Button asChild>
      <Link href="/templates/new">
        <Plus aria-hidden />
        New template
      </Link>
    </Button>
  );

  return (
    <PageContainer>
      <TemplateFontFaces fonts={fonts} />
      <PageHeader
        title="Brand templates"
        description="Reusable looks for your clips: subtitle and hook style, framing, transitions, watermark and intro/outro."
        actions={templates.data?.length ? newButton : undefined}
      />
      {templates.isLoading ? (
        <CardGridSkeleton count={4} aspect="vertical" />
      ) : templates.isError ? (
        <ErrorState error={templates.error} onRetry={() => void templates.refetch()} />
      ) : !templates.data?.length ? (
        <EmptyState
          icon={Palette}
          title="No brand templates yet"
          description="Create a template to give every clip the same subtitles, hook style, watermark and intro/outro."
        >
          {newButton}
        </EmptyState>
      ) : (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {templates.data.map((t) => (
            <li key={t.id} className="group relative flex flex-col gap-3 rounded-xl border border-border bg-card p-3 transition-colors hover:border-foreground/15">
              <Link
                href={`/templates/${t.id}`}
                className="flex justify-center rounded-lg bg-surface-2/40 py-3 outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
                aria-label={`Edit ${t.name}`}
              >
                <TemplatePreview template={t} assets={assets.data ?? []} fonts={fonts} width={150} />
              </Link>
              <div className="flex items-start gap-2">
                <div className="min-w-0 flex-1">
                  <p className="flex flex-wrap items-center gap-1.5 text-sm font-semibold">
                    <span className="break-words">{t.name}</span>
                    {t.is_default ? (
                      <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-primary/15 px-1.5 py-0.5 text-[10px] font-medium text-primary">
                        <Star className="size-2.5 fill-current" aria-hidden />
                        Default
                      </span>
                    ) : null}
                  </p>
                  <p className="mt-0.5 line-clamp-2 text-[11px] text-muted-foreground">{templateFeatures(t).join(" · ")}</p>
                </div>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${t.name}`}>
                      <MoreHorizontal aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem asChild>
                      <Link href={`/templates/${t.id}`}>
                        <Pencil aria-hidden />
                        Edit
                      </Link>
                    </DropdownMenuItem>
                    <DropdownMenuItem onSelect={() => setDefault(t, !t.is_default)}>
                      <Star aria-hidden />
                      {t.is_default ? "Unset default" : "Set as default"}
                    </DropdownMenuItem>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem variant="destructive" onSelect={() => setToDelete(t)}>
                      <Trash2 aria-hidden />
                      Delete
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            </li>
          ))}
        </ul>
      )}

      <AlertDialog open={!!toDelete} onOpenChange={(o) => !o && setToDelete(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete “{toDelete?.name}”?</AlertDialogTitle>
            <AlertDialogDescription>
              Clips that already use it keep their current look. Projects set to use it fall back to no template.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={() => {
                if (!toDelete) return;
                const name = toDelete.name;
                del.mutate(toDelete.id, { onSuccess: () => toast.success(`Deleted “${name}”`) });
                setToDelete(null);
              }}
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </PageContainer>
  );
}
