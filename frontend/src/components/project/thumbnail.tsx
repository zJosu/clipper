"use client";

import { Film } from "lucide-react";
import { useState } from "react";

import { mediaUrl } from "@/lib/api/client";
import { cn } from "@/lib/utils";

export interface ThumbnailProps {
  /** Backend media path (/api/media/...) or absolute URL. */
  src: string | null | undefined;
  alt: string;
  className?: string;
  /** Classes for the <img> itself (object-fit etc.). */
  imgClassName?: string;
}

/**
 * Thumbnail image with a neutral fallback when missing or broken. Uses a plain <img> because the
 * sources are local backend media or remote platform thumbnails that don't benefit from next/image.
 */
export function Thumbnail({ src, alt, className, imgClassName }: ThumbnailProps) {
  const url = mediaUrl(src);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const failed = !url || failedUrl === url;

  return (
    <div className={cn("relative overflow-hidden bg-surface-2", className)}>
      {failed ? (
        <div className="absolute inset-0 flex items-center justify-center bg-[radial-gradient(circle_at_50%_40%,var(--color-surface-2),var(--color-card))]">
          <Film className="size-6 text-muted-foreground/50" aria-hidden />
        </div>
      ) : (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={url}
          alt={alt}
          loading="lazy"
          decoding="async"
          onError={() => setFailedUrl(url)}
          className={cn("absolute inset-0 size-full object-cover", imgClassName)}
        />
      )}
    </div>
  );
}
