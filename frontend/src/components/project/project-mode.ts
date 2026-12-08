import type { ProjectRead } from "@/lib/api/types";

/**
 * Which view a project needs: the processing view while its last pipeline / re-analysis job is
 * pending, running, paused or failed without usable clips; the results view otherwise.
 */
export function projectMode(project: ProjectRead): "processing" | "results" {
  const job = project.last_job;
  if (job) {
    if (job.status === "queued" || job.status === "running" || job.status === "needs_attention") return "processing";
    if (job.status === "failed" || job.status === "interrupted" || job.status === "cancelled") {
      return job.kind === "pipeline" || project.clip_count === 0 ? "processing" : "results";
    }
    return "results";
  }
  return project.status === "ready" ? "results" : "processing";
}
