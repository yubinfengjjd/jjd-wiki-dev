import { useCallback, useRef, useState } from 'react';

/**
 * 1:1 Before/After split slider: the replica renders as the base layer and the
 * pixel-aligned original half (`?crop=left`) is clipped on top with a pure-GPU
 * `clip-path: inset(...)`. Pointer capture + keyboard arrows on a `role="slider"`
 * handle keep dragging at 60fps with zero layout work.
 */
export function BeforeAfterSlider({
  originalUrl,
  replicaUrl,
  alt,
  initialPosition = 50,
  onOpenLightbox,
}: {
  originalUrl: string;
  replicaUrl: string;
  alt: string;
  initialPosition?: number;
  /** When provided, double-click (or Enter) opens the lightbox. */
  onOpenLightbox?: () => void;
}) {
  const trackRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState(initialPosition);
  const dragging = useRef(false);

  const posFromClientX = useCallback((clientX: number) => {
    const track = trackRef.current;
    if (!track) return pos;
    const rect = track.getBoundingClientRect();
    if (rect.width <= 0) return pos;
    const next = ((clientX - rect.left) / rect.width) * 100;
    return Math.min(100, Math.max(0, next));
  }, [pos]);

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    dragging.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    setPos(posFromClientX(e.clientX));
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging.current) return;
    setPos(posFromClientX(e.clientX));
  };
  const onPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    dragging.current = false;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
      e.preventDefault();
      setPos((p) => Math.max(0, p - 5));
    } else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
      e.preventDefault();
      setPos((p) => Math.min(100, p + 5));
    } else if (e.key === 'Home') {
      e.preventDefault();
      setPos(0);
    } else if (e.key === 'End') {
      e.preventDefault();
      setPos(100);
    } else if (e.key === 'Enter' && onOpenLightbox) {
      e.preventDefault();
      onOpenLightbox();
    }
  };

  const rounded = Math.round(pos);

  return (
    <div className="ba-frame" data-testid="before-after-frame">
      <div className="ba-ruler" aria-hidden="true">
        <span className="ba-ruler-side left">原图 ORIGINAL</span>
        <span className="ba-ruler-pct">{rounded}%</span>
        <span className="ba-ruler-side right">复刻 REPLICA</span>
      </div>
      <div
        ref={trackRef}
        className="ba-slider"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onDoubleClick={onOpenLightbox}
        data-testid="before-after-slider"
      >
        <img className="ba-base" src={replicaUrl} alt={alt} draggable={false} decoding="async" />
        <div className="ba-overlay" style={{ clipPath: `inset(0 ${100 - pos}% 0 0)` }}>
          <img src={originalUrl} alt="" draggable={false} decoding="async" />
        </div>
        <div className="ba-divider" style={{ left: `${pos}%` }} aria-hidden="true" />
        <div
          className="ba-handle"
          role="slider"
          tabIndex={0}
          aria-label="拖动分割线对比原图与复刻"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={rounded}
          aria-valuetext={`${rounded}% 原图`}
          style={{ left: `${pos}%` }}
          onKeyDown={onKeyDown}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
        />
      </div>
    </div>
  );
}
