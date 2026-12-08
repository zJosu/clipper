"use client";

import { Clapperboard, HardDrive, Link2, MoreHorizontal, Trash2 } from "lucide-react";
import Link from "next/link";

import { StatusBadge } from "@/components/common";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { ProjectSummary } from "@/lib/api/types";
import { formatDateTime, formatDuration, relativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

import { Thumbnail } from "./thumbnail";

export interface ProjectCardProps {
  project: ProjectSummary;
  /** Show the actions menu (delete). */
  onDelete?: (project: ProjectSummary) => void;
  className?: string;
}

/** Project tile: thumbnail, status, title, clip count, duration and last update. */
export function ProjectCard({ project, onDelete, className }: ProjectCardProps) {
  const href = `/projects/${project.id}`;
  const SourceIcon = project.source_type === "local" ? HardDrive : Link2;
  return (
    <article
      className={cn(
        "group relative flex flex-col overflow-hidden rounded-xl border border-border bg-card transition-[border-color,transform,box-shadow] duration-200",
        "hover:-translate-y-0.5 hover:border-foreground/15 hover:shadow-lg hover:shadow-black/20 focus-within:border-primary/40",
        className,
      )}
    >
      <div className="relative">
        <Thumbnail
          src={project.thumbnail_url}
          alt=""
          className="aspect-video"
          imgClassName="transition-transform duration-300 group-hover:scale-[1.03]"
        />
        <div className="absolute top-2 left-2">
          <StatusBadge status={project.status} className="bg-background/80 backdrop-blur" />
        </div>
        {project.duration ? (
          <span className="absolute right-2 bottom-2 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10.5px] text-white tabular-nums">
            {formatDuration(project.duration)}
          </span>
        ) : null}
      </div>
      <div className="flex flex-1 flex-col gap-1.5 p-3">
        <h3 className="line-clamp-2 text-sm font-medium leading-snug">
          <Link href={href} className="outline-none after:absolute after:inset-0 after:z-0 after:content-['']">
            {project.title}
          </Link>
        </h3>
        {project.author ? <p className="truncate text-xs text-muted-foreground">{project.author}</p> : null}
        <div className="mt-auto flex items-center gap-3 pt-1 text-[11px] text-muted-foreground tabular-nums">
          <span className="inline-flex items-center gap-1">
            <Clapperboard className="size-3" aria-hidden />
            {project.clip_count} clip{project.clip_count === 1 ? "" : "s"}
          </span>
          <span className="inline-flex items-center gap-1" title={project.source_type === "local" ? "Local file" : project.source_url ?? ""}>
            <SourceIcon className="size-3" aria-hidden />
            {project.source_type === "local" ? "Local" : project.source_type === "youtube" ? "YouTube" : "Web"}
          </span>
          <time className="ml-auto" dateTime={project.updated_at} title={formatDateTime(project.updated_at)}>
            {relativeTime(project.updated_at)}
          </time>
        </div>
      </div>
      {onDelete ? (
        <div className="absolute top-2 right-2 z-10 opacity-100 transition-opacity duration-150 sm:opacity-0 sm:group-focus-within:opacity-100 sm:group-hover:opacity-100 has-[[data-state=open]]:opacity-100">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="secondary" size="icon-sm" aria-label={`Actions for ${project.title}`} className="bg-background/80 backdrop-blur">
                <MoreHorizontal />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-44">
              <DropdownMenuItem asChild>
                <Link href={href}>Open project</Link>
              </DropdownMenuItem>
              {project.source_url ? (
                <DropdownMenuItem asChild>
                  <a href={project.source_url} target="_blank" rel="noreferrer noopener">
                    Open source URL
                  </a>
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={() => onDelete(project)}>
                <Trash2 aria-hidden />
                Delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      ) : null}
    </article>
  );
}
