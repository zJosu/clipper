import { describe, expect, it } from "vitest";

import { basisUnavailableReason, isRightsDraftValid } from "@/components/dashboard/rights-rules";
import { looksLikeUrl, normalizeSourceUrl } from "@/components/dashboard/source-url";
import { projectMode } from "@/components/project/project-mode";
import type { JobRead, ProjectRead, RightsAssessment } from "@/lib/api/types";

describe("normalizeSourceUrl", () => {
  it("accepts http(s) URLs and adds https to bare YouTube links", () => {
    expect(normalizeSourceUrl(" https://www.youtube.com/watch?v=abc ")).toBe("https://www.youtube.com/watch?v=abc");
    expect(normalizeSourceUrl("youtu.be/abc")).toBe("https://youtu.be/abc");
    expect(normalizeSourceUrl("www.youtube.com/watch?v=x")).toBe("https://www.youtube.com/watch?v=x");
  });
  it("rejects non-URLs and other schemes", () => {
    expect(normalizeSourceUrl("")).toBeNull();
    expect(normalizeSourceUrl("hello world")).toBeNull();
    expect(normalizeSourceUrl("ftp://example.com/x")).toBeNull();
    expect(normalizeSourceUrl("javascript:alert(1)")).toBeNull();
  });
  it("detects pasted URLs", () => {
    expect(looksLikeUrl("https://x.com/a")).toBe(true);
    expect(looksLikeUrl("some text")).toBe(false);
  });
});

const rights = (over: Partial<RightsAssessment> = {}): RightsAssessment => ({
  license_kind: "standard",
  license_label: "Standard YouTube License",
  license_url: null,
  reuse_allowed_by_license: false,
  requires_user_confirmation: true,
  download_permitted: true,
  blocking_reason: null,
  warnings: [],
  checked_at: "2026-12-06T00:00:00Z",
  claimed_license: null,
  ...over,
});

describe("rights rules", () => {
  it("blocks CC / public domain bases without a matching license (mirrors backend)", () => {
    expect(basisUnavailableReason("creative_commons", rights())).not.toBeNull();
    expect(basisUnavailableReason("public_domain", rights())).not.toBeNull();
    expect(basisUnavailableReason("own_content", rights())).toBeNull();
    expect(basisUnavailableReason("creative_commons", rights({ claimed_license: "creative_commons" }))).toBeNull();
    expect(basisUnavailableReason("creative_commons", rights({ license_kind: "local_file" }))).toBeNull();
    expect(
      basisUnavailableReason("creative_commons", rights({ license_kind: "creative_commons", reuse_allowed_by_license: false })),
    ).not.toBeNull();
  });
  it("requires confirmation, a basis and a long enough note for 'other'", () => {
    expect(isRightsDraftValid({ confirmed: false, basis: "own_content", note: "" }, null)).toBe(false);
    expect(isRightsDraftValid({ confirmed: true, basis: null, note: "" }, null)).toBe(false);
    expect(isRightsDraftValid({ confirmed: true, basis: "own_content", note: "" }, null)).toBe(true);
    expect(isRightsDraftValid({ confirmed: true, basis: "other", note: "short" }, null)).toBe(false);
    expect(isRightsDraftValid({ confirmed: true, basis: "other", note: "Signed agreement 2026" }, null)).toBe(true);
  });
});

function project(job: Partial<JobRead> | null, clipCount = 0, status: ProjectRead["status"] = "processing"): ProjectRead {
  return {
    status,
    clip_count: clipCount,
    last_job: job ? ({ kind: "pipeline", status: "running", ...job } as JobRead) : null,
  } as ProjectRead;
}

describe("projectMode", () => {
  it("shows processing while the last job is pending or paused", () => {
    expect(projectMode(project({ status: "queued" }))).toBe("processing");
    expect(projectMode(project({ status: "running" }, 5))).toBe("processing");
    expect(projectMode(project({ status: "needs_attention" }))).toBe("processing");
  });
  it("shows results once succeeded, or after a failed re-analysis that left clips", () => {
    expect(projectMode(project({ status: "succeeded" }, 3, "ready"))).toBe("results");
    expect(projectMode(project({ status: "failed", kind: "reanalyze" }, 3))).toBe("results");
    expect(projectMode(project({ status: "failed", kind: "reanalyze" }, 0))).toBe("processing");
    expect(projectMode(project({ status: "failed", kind: "pipeline" }, 3))).toBe("processing");
  });
  it("falls back to project status without a job", () => {
    expect(projectMode(project(null, 0, "ready"))).toBe("results");
    expect(projectMode(project(null, 0, "queued"))).toBe("processing");
  });
});
