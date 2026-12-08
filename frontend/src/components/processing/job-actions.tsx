"use client";

import { Ban, Loader2, Play, RotateCw } from "lucide-react";
import { useState } from "react";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { useCancelJob, useContinueJob, useRetryJob } from "@/lib/api/hooks";
import type { JobRead, JobStatus } from "@/lib/api/types";

/** Statuses the backend accepts for each action (services/jobs.py). */
export const CANCELLABLE: readonly JobStatus[] = ["queued", "running", "needs_attention", "interrupted"];
export const RETRYABLE: readonly JobStatus[] = ["failed", "cancelled", "interrupted", "needs_attention"];

export function canCancel(job: JobRead): boolean {
  return CANCELLABLE.includes(job.status);
}
export function canRetry(job: JobRead): boolean {
  return RETRYABLE.includes(job.status);
}
export function canContinue(job: JobRead): boolean {
  return job.status === "needs_attention";
}

/** Cancel button with confirmation dialog. */
export function CancelJobButton({
  job,
  size = "default",
  variant = "outline",
  label = "Cancel",
}: {
  job: JobRead;
  size?: "default" | "sm" | "xs";
  variant?: "outline" | "ghost" | "destructive";
  label?: string;
}) {
  const [open, setOpen] = useState(false);
  const cancel = useCancelJob();
  return (
    <>
      <Button variant={variant} size={size} onClick={() => setOpen(true)} disabled={cancel.isPending}>
        {cancel.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Ban aria-hidden />}
        {label}
      </Button>
      <AlertDialog open={open} onOpenChange={(o) => !cancel.isPending && setOpen(o)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Cancel this job?</AlertDialogTitle>
            <AlertDialogDescription>
              “{job.title}” will stop and its temporary files will be removed. Completed stages stay cached, so a
              retry resumes where it left off.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={cancel.isPending}>Keep running</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={cancel.isPending}
              onClick={() => cancel.mutate(job.id, { onSettled: () => setOpen(false) })}
            >
              {cancel.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Ban aria-hidden />}
              Cancel job
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

export function RetryJobButton({
  job,
  size = "default",
  variant = "default",
  label = "Retry",
}: {
  job: JobRead;
  size?: "default" | "sm" | "xs";
  variant?: "default" | "outline" | "ghost" | "secondary";
  label?: string;
}) {
  const retry = useRetryJob();
  return (
    <Button variant={variant} size={size} onClick={() => retry.mutate(job.id)} disabled={retry.isPending}>
      {retry.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <RotateCw aria-hidden />}
      {label}
    </Button>
  );
}

export function ContinueJobButton({
  job,
  size = "default",
  variant = "outline",
  label = "Continue without AI",
}: {
  job: JobRead;
  size?: "default" | "sm" | "xs";
  variant?: "default" | "outline" | "ghost" | "secondary";
  label?: string;
}) {
  const cont = useContinueJob();
  return (
    <Button variant={variant} size={size} onClick={() => cont.mutate(job.id)} disabled={cont.isPending}>
      {cont.isPending ? <Loader2 className="animate-spin" aria-hidden /> : <Play aria-hidden />}
      {label}
    </Button>
  );
}
