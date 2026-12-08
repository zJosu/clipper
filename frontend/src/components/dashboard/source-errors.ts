import { API_BASE_URL, toErrorInfo } from "@/lib/api/client";

export interface FriendlyError {
  code: string;
  title: string;
  description: string;
  /** The user can fix it by trying again (backend down, transient network…). */
  retryable: boolean;
}

/**
 * Human messages for errors raised while probing / importing a source. The backend message is kept
 * as the description when it is more specific than our generic text.
 */
export function describeSourceError(err: unknown): FriendlyError {
  const info = toErrorInfo(err);
  const code = String(info.code);
  const msg = info.message;
  const make = (title: string, description: string, retryable = false): FriendlyError => ({
    code,
    title,
    description,
    retryable,
  });

  switch (code) {
    case "network_error":
      return make(
        "Backend not reachable",
        `ClipStudio can't reach the local backend at ${API_BASE_URL}. Start it and try again.`,
        true,
      );
    case "invalid_url":
      return make("Invalid URL", msg || "Paste a full video URL, e.g. https://www.youtube.com/watch?v=…");
    case "unsupported_source":
      return make("Unsupported source", msg || "This site or link type is not supported.");
    case "video_private":
      return make("This video is private", "Private videos can't be imported. Ask the owner for the original file.");
    case "video_unavailable":
      return make("Video unavailable", msg || "The video was removed or is not available.");
    case "video_drm":
      return make("Protected content", "This video is DRM-protected. ClipStudio never bypasses copy protection.");
    case "login_required":
      return make(
        "Sign-in required",
        "This video requires an account (age or membership restricted). ClipStudio doesn't use browser cookies or bypass restrictions.",
      );
    case "download_not_authorized":
      return make("Download not authorized", msg || "The platform doesn't allow downloading this video.");
    case "license_unverifiable":
      return make("License can't be verified", msg);
    case "rights_not_confirmed":
      return make("Confirm your rights", msg);
    case "insufficient_disk_space":
      return make("Not enough disk space", msg || "Free up space on your disk and try again.", true);
    case "invalid_media":
      return make("Unreadable file", msg || "FFmpeg couldn't read this file. Try another video format.");
    case "no_video_stream":
      return make("No video track", msg || "This file doesn't contain a video stream.");
    case "download_failed":
      return make("Download failed", msg, true);
    case "validation_error":
      return make("Invalid request", msg);
    case "conflict":
      return make("Already in use", msg);
    default:
      return make("Something went wrong", msg || "Unexpected error.", info.recoverable);
  }
}
