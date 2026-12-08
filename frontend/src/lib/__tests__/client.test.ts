import { afterEach, describe, expect, it, vi } from "vitest";

import { API_BASE_URL, ApiError, apiFetch, buildUrl, mediaUrl, parseErrorBody, wsUrl } from "@/lib/api/client";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("url helpers", () => {
  it("builds query strings skipping empty values", () => {
    expect(buildUrl("/api/jobs", { status: "running", project_id: undefined, limit: 20, q: "" })).toBe(
      `${API_BASE_URL}/api/jobs?status=running&limit=20`,
    );
  });
  it("repeats array query parameters", () => {
    expect(buildUrl("/api/jobs", { status: ["queued", "running"], limit: 5 })).toBe(
      `${API_BASE_URL}/api/jobs?status=queued&status=running&limit=5`,
    );
  });
  it("prefixes media paths and keeps absolute URLs", () => {
    expect(mediaUrl("/api/media/clips/x/preview?v=1")).toBe(`${API_BASE_URL}/api/media/clips/x/preview?v=1`);
    expect(mediaUrl("https://i.ytimg.com/vi/x/hq.jpg")).toBe("https://i.ytimg.com/vi/x/hq.jpg");
    expect(mediaUrl(null)).toBeNull();
  });
  it("derives the websocket url", () => {
    expect(wsUrl()).toBe(`${API_BASE_URL.replace(/^http/, "ws")}/api/ws`);
  });
});

describe("parseErrorBody", () => {
  it("parses ErrorResponse", () => {
    const err = parseErrorBody(403, {
      error: { code: "video_private", message: "This video is private", recoverable: false, details: { id: "x" } },
    });
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("video_private");
    expect(err.message).toBe("This video is private");
    expect(err.status).toBe(403);
    expect(err.details).toEqual({ id: "x" });
  });
  it("parses FastAPI validation errors", () => {
    const err = parseErrorBody(422, { detail: [{ loc: ["body", "url"], msg: "Field required", type: "missing" }] });
    expect(err.code).toBe("validation_error");
    expect(err.message).toBe("url: Field required");
  });
  it("handles unknown bodies", () => {
    const err = parseErrorBody(502, "<html>bad gateway</html>", "Bad Gateway");
    expect(err.code).toBe("http_error");
    expect(err.recoverable).toBe(true);
    expect(err.message).toBe("502 Bad Gateway");
  });
});

describe("apiFetch", () => {
  it("maps network failures to network_error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(apiFetch("/api/system/health")).rejects.toMatchObject({
      code: "network_error",
      message: "Backend not reachable",
      status: 0,
    });
  });
  it("sends JSON and parses JSON responses", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ id: "p1" }), { status: 201, headers: { "content-type": "application/json" } }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const out = await apiFetch<{ id: string }>("/api/projects", { method: "POST", body: { a: 1 } });
    expect(out).toEqual({ id: "p1" });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(`${API_BASE_URL}/api/projects`);
    expect(init.body).toBe('{"a":1}');
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });
  it("returns undefined for 204 and throws ApiError for error responses", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
    await expect(apiFetch("/api/clips/x", { method: "DELETE" })).resolves.toBeUndefined();

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ error: { code: "not_reviewed", message: "Review first", recoverable: true } }), {
          status: 409,
          headers: { "content-type": "application/json" },
        }),
      ),
    );
    await expect(apiFetch("/api/clips/x/export", { method: "POST" })).rejects.toMatchObject({
      code: "not_reviewed",
      status: 409,
      recoverable: true,
    });
  });
});
