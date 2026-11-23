// Thread mode: the post's downloaded images, as a grid of thumbnails with a click-to-enlarge viewer.

import { useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, ImageOff, X } from "lucide-react";
import type { ThreadMedia } from "../api";
import { cx } from "../ui";

const KIND_LABEL: Record<string, string> = {
  image: "Image", gallery: "Image", preview: "Preview image", video_thumbnail: "Video thumbnail",
};

function label(m: ThreadMedia, total: number): string {
  const base = KIND_LABEL[m.kind] ?? "Image";
  return total > 1 && (m.kind === "gallery" || m.kind === "image") ? `${base} ${m.position} of ${total}` : base;
}

/** Thumbnails (or one large image). Images that could not be downloaded say why. */
export function MediaGallery({ media, layout = "grid" }: { media: ThreadMedia[]; layout?: "grid" | "column" }) {
  const [open, setOpen] = useState<number | null>(null);
  if (media.length === 0) return null;
  const shown = media.filter((m) => m.src !== null);
  const single = media.length === 1;
  return (
    <>
      <ul className={cx(layout === "column" || single ? "flex flex-col gap-3" : "grid grid-cols-2 gap-3 sm:grid-cols-3")} data-testid="thread-media">
        {media.map((m) => (
          <li key={m.position} className="flex min-w-0 flex-col gap-1">
            {m.src !== null ? (
              <button
                type="button"
                onClick={() => setOpen(shown.findIndex((x) => x.position === m.position))}
                className="group relative overflow-hidden rounded-md border border-line bg-sunken"
                aria-label={`Enlarge ${label(m, media.length).toLowerCase()}${m.caption ? `: ${m.caption}` : ""}`}
              >
                <img
                  src={m.src} alt={m.caption ?? label(m, media.length)} loading="lazy"
                  className={cx("w-full object-contain transition-opacity group-hover:opacity-90",
                    single || layout === "column" ? "max-h-80 min-h-24" : "h-32 object-cover")}
                />
                {m.kind === "video_thumbnail" ? (
                  <span className="absolute left-2 top-2 rounded bg-ink/80 px-1.5 py-px text-[11px] font-medium text-bg">Video thumbnail</span>
                ) : null}
              </button>
            ) : (
              <div className={cx("flex flex-col items-center justify-center gap-1.5 rounded-md border border-dashed border-line-strong px-3 text-center text-[12px] text-muted",
                single || layout === "column" ? "py-6" : "h-32")}>
                <ImageOff size={18} className="text-faint" aria-hidden="true" />
                <span>{label(m, media.length)} {m.status_text}</span>
                <a href={m.url} target="_blank" rel="noreferrer noopener" className="break-all text-[11px] text-faint underline underline-offset-2">original address</a>
              </div>
            )}
            {m.caption ? <span className="text-[12px] leading-4 text-muted">{m.caption}</span> : null}
          </li>
        ))}
      </ul>
      {open !== null && open >= 0 ? (
        <ImageViewer images={shown} index={open} total={media.length} onIndex={setOpen} onClose={() => setOpen(null)} />
      ) : null}
    </>
  );
}

function ImageViewer({ images, index, total, onIndex, onClose }: {
  images: ThreadMedia[]; index: number; total: number; onIndex: (i: number) => void; onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const m = images[index];
  const many = images.length > 1;

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "ArrowRight" && many) onIndex((index + 1) % images.length);
      if (event.key === "ArrowLeft" && many) onIndex((index - 1 + images.length) % images.length);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [index, images.length, many, onIndex]);

  if (!m || m.src === null) return null;
  return (
    <dialog
      ref={ref}
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === ref.current) onClose(); }}
      className="m-auto max-h-[94vh] w-[min(96vw,1200px)] rounded-lg border border-line bg-surface p-0 text-ink backdrop:bg-black/70"
      aria-label="Image viewer"
    >
      <div className="flex items-center justify-between gap-4 border-b border-line px-5 py-3">
        <div className="min-w-0 text-sm">
          <span className="font-medium">{label(m, total)}</span>
          {m.width && m.height ? <span className="text-muted"> · {m.width} x {m.height}</span> : null}
        </div>
        <div className="flex items-center gap-1">
          {many ? (
            <>
              <button type="button" aria-label="Previous image" className="rounded p-1.5 text-muted hover:bg-sunken hover:text-ink" onClick={() => onIndex((index - 1 + images.length) % images.length)}>
                <ChevronLeft size={18} aria-hidden="true" />
              </button>
              <button type="button" aria-label="Next image" className="rounded p-1.5 text-muted hover:bg-sunken hover:text-ink" onClick={() => onIndex((index + 1) % images.length)}>
                <ChevronRight size={18} aria-hidden="true" />
              </button>
            </>
          ) : null}
          <button type="button" aria-label="Close" className="rounded p-1.5 text-muted hover:bg-sunken hover:text-ink" onClick={onClose}>
            <X size={18} aria-hidden="true" />
          </button>
        </div>
      </div>
      <div className="flex justify-center bg-sunken p-3">
        <img src={m.src} alt={m.caption ?? label(m, total)} className="max-h-[74vh] w-auto max-w-full object-contain" />
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-3 text-[13px]">
        <span className="text-ink">{m.caption ?? ""}</span>
        {m.downloaded_from ? (
          <a href={m.downloaded_from} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 text-accent-ink underline underline-offset-2">
            Original <ExternalLink size={12} aria-hidden="true" />
          </a>
        ) : null}
      </div>
    </dialog>
  );
}
