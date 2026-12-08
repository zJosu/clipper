import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { queryKeys } from "@/lib/api/keys";
import type { ClipList, ClipRead, JobRead, ProjectSummary } from "@/lib/api/types";
import { applyWsEvent } from "@/lib/ws";

function job(overrides: Partial<JobRead> = {}): JobRead {
  return {
    id: "j1",
    project_id: "p1",
    kind: "pipeline",
    status: "running",
    title: "Generate clips",
    stages: [],
    current_stage: "transcribe",
    progress: 0.4,
    message: "",
    error: null,
    result: {},
    created_at: "2026-12-06T10:00:00Z",
    started_at: "2026-12-06T10:00:01Z",
    finished_at: null,
    ...overrides,
  };
}

function clip(overrides: Partial<ClipRead> = {}): ClipRead {
  return { id: "c1", project_id: "p1", title: "A", ...overrides } as ClipRead;
}

describe("applyWsEvent", () => {
  it("updates job detail and list entries in place", () => {
    const qc = new QueryClient();
    qc.setQueryData(queryKeys.jobs({ limit: 100 }), [job({ progress: 0.1 })]);
    applyWsEvent(qc, { type: "job.updated", data: job({ progress: 0.5 }) });
    expect(qc.getQueryData<JobRead>(queryKeys.job("j1"))?.progress).toBe(0.5);
    expect(qc.getQueryData<JobRead[]>(queryKeys.jobs({ limit: 100 }))?.[0].progress).toBe(0.5);
    // same status → list not invalidated
    expect(qc.getQueryState(queryKeys.jobs({ limit: 100 }))?.isInvalidated).toBe(false);
    applyWsEvent(qc, { type: "job.updated", data: job({ status: "succeeded", progress: 1 }) });
    expect(qc.getQueryState(queryKeys.jobs({ limit: 100 }))?.isInvalidated).toBe(true);
  });

  it("patches clips in project lists and library lists, and removes deleted clips", () => {
    const qc = new QueryClient();
    qc.setQueryData(queryKeys.projectClips("p1", "score"), [clip(), clip({ id: "c2" })]);
    qc.setQueryData<ClipList>(queryKeys.library({}), { items: [clip()], total: 1 });
    applyWsEvent(qc, { type: "clip.updated", data: clip({ title: "B" }) });
    expect(qc.getQueryData<ClipRead[]>(queryKeys.projectClips("p1", "score"))?.[0].title).toBe("B");
    expect(qc.getQueryData<ClipList>(queryKeys.library({}))?.items[0].title).toBe("B");
    expect(qc.getQueryData<ClipRead>(queryKeys.clip("c1"))?.title).toBe("B");

    applyWsEvent(qc, { type: "clip.deleted", data: { id: "c1" } });
    expect(qc.getQueryData<ClipRead[]>(queryKeys.projectClips("p1", "score"))?.map((c) => c.id)).toEqual(["c2"]);
    expect(qc.getQueryData<ClipList>(queryKeys.library({}))).toEqual({ items: [], total: 0 });
    expect(qc.getQueryData(queryKeys.clip("c1"))).toBeUndefined();
  });

  it("keeps status-filtered library lists consistent when a clip is approved", () => {
    const qc = new QueryClient();
    qc.setQueryData<ClipList>(queryKeys.library({ status: "proposed" }), {
      items: [clip({ status: "proposed" }), clip({ id: "c2", status: "proposed" })],
      total: 2,
    });
    qc.setQueryData<ClipList>(queryKeys.library({ status: "approved" }), { items: [], total: 0 });
    qc.setQueryData<ClipList>(queryKeys.library({}), { items: [clip({ status: "proposed" })], total: 1 });
    applyWsEvent(qc, { type: "clip.updated", data: clip({ status: "approved" }) });
    const proposed = qc.getQueryData<ClipList>(queryKeys.library({ status: "proposed" }));
    expect(proposed?.items.map((c) => c.id)).toEqual(["c2"]);
    expect(proposed?.total).toBe(1);
    expect(qc.getQueryData<ClipList>(queryKeys.library({}))?.items[0].status).toBe("approved");
    // the clip must appear under "Approved": the library is refetched
    expect(qc.getQueryState(queryKeys.library({ status: "approved" }))?.isInvalidated).toBe(true);
  });

  it("does not invalidate library lists for edits that keep the status", () => {
    const qc = new QueryClient();
    qc.setQueryData<ClipList>(queryKeys.library({ status: "proposed" }), {
      items: [clip({ status: "proposed" })],
      total: 1,
    });
    applyWsEvent(qc, { type: "clip.updated", data: clip({ status: "proposed", title: "New" }) });
    expect(qc.getQueryState(queryKeys.library({ status: "proposed" }))?.isInvalidated).toBe(false);
  });

  it("merges project summaries and drops deleted projects", () => {
    const qc = new QueryClient();
    const summary = { id: "p1", title: "Old", status: "processing", clip_count: 0 } as ProjectSummary;
    qc.setQueryData(queryKeys.projects({}), [summary]);
    applyWsEvent(qc, { type: "project.updated", data: { ...summary, title: "New", status: "ready" } });
    expect(qc.getQueryData<ProjectSummary[]>(queryKeys.projects({}))?.[0]).toMatchObject({ title: "New", status: "ready" });
    applyWsEvent(qc, { type: "project.deleted", data: { id: "p1" } });
    expect(qc.getQueryData<ProjectSummary[]>(queryKeys.projects({}))).toEqual([]);
  });

  it("drops unobserved clip lists when the clip set of a project changes", () => {
    const qc = new QueryClient();
    qc.setQueryData(queryKeys.projectClips("p1", "score"), [clip()]);
    qc.setQueryData(queryKeys.projectClips("p2", "score"), [clip({ id: "c9", project_id: "p2" })]);
    qc.setQueryData<ClipList>(queryKeys.library({}), { items: [clip()], total: 1 });
    applyWsEvent(qc, { type: "clips.changed", data: { project_id: "p1" } });
    // nothing observes these lists, so stale (possibly deleted) clips must not be rendered on the next mount
    expect(qc.getQueryData(queryKeys.projectClips("p1", "score"))).toBeUndefined();
    expect(qc.getQueryData(queryKeys.library({}))).toBeUndefined();
    expect(qc.getQueryData(queryKeys.projectClips("p2", "score"))).toHaveLength(1);
  });

  it("refreshes clips when a re-analysis finishes", () => {
    const qc = new QueryClient();
    qc.setQueryData(queryKeys.projectClips("p1", "score"), [clip()]);
    qc.setQueryData(queryKeys.jobs({ limit: 100 }), [job({ kind: "reanalyze" })]);
    applyWsEvent(qc, { type: "job.updated", data: job({ kind: "reanalyze", status: "succeeded", progress: 1 }) });
    expect(qc.getQueryData(queryKeys.projectClips("p1", "score"))).toBeUndefined();
  });
});
